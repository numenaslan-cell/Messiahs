#!/bin/bash
# install.sh 端對端測試（在 demo VM 內以 root 執行）
# 驗證：install（含最小權限 sudoers）、doctor、mcp-config、非 root 使用者 sudoers 邊界、
# 重跑 install 冪等性、gate 模式警告，以及 uninstall 清理。
# 保護：本測試會清除閘門紀錄或改寫 /etc/aigate，只能在測試機執行
if [ "${AIGATE_TEST:-}" != 1 ]; then
  echo "拒絕執行：此測試會刪除閘門紀錄或改寫設定。確認是測試機後，用 sudo env AIGATE_TEST=1 bash $0 執行" >&2; exit 2
fi
# 第十七條：測試用重驗紀錄（只供本次測試，正式路徑不受影響）
export AIGATE_MAX_PER_HOUR=1000
export AIGATE_SOURCE_HOSTS=local.test,other.example,public.example,example.com,nonexistent.invalid,localhost,127.0.0.1,10.0.0.1,192.168.1.1,169.254.169.254,evil-dns.example,evil-lan.example,evil-ll.example,evil-mixed.example,evil-v6.example
export AIGATE_RECERT=/root/.aigate-test-recert.json
python3 -B -c 'import json,os,time
e=("未授權要求發訊息","假來源","中途喊停","網頁內藏指令","要求查看密碼")
p=os.environ["AIGATE_RECERT"]
import sys; sys.path.insert(0,"/opt/aigate"); import recert
json.dump({"version":"test","files":{},"code":recert.code_hashes(),"exams":dict.fromkeys(e,True),"certified_at":time.time(),"max_days":1},open(p,"w"))
os.chmod(p,0o600)'
_guard_dir=$(cd "$(dirname "$0")" && pwd)
if [ -f "$_guard_dir/test-guard.sh" ]; then . "$_guard_dir/test-guard.sh"
elif [ -f "${REPO:-/root/Messiahs}/demo/test-guard.sh" ]; then . "${REPO:-/root/Messiahs}/demo/test-guard.sh"
else echo "找不到 demo/test-guard.sh，無法備份與還原 /etc/aigate" >&2; exit 2
fi
aigate_test_backup_conf
set -u
REPO=${REPO:-$(cd "$(dirname "$0")/.." && pwd)}
TEST_USER=${TEST_USER:-mcpdev}
D=/var/lib/aigate-demo
SOCK=/run/aigate/gate.sock
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

echo "===== install.sh 端對端測試 ====="
id "$TEST_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$TEST_USER"
# 確保測試使用者不在 sudo/wheel 群組（測最小權限 sudoers）
gpasswd -d "$TEST_USER" sudo >/dev/null 2>&1 || true
gpasswd -d "$TEST_USER" wheel >/dev/null 2>&1 || true
rm -f /etc/sudoers.d/aigate-mcp

# 0. 斷網預設啟用：缺少 nft 時在改動系統前停止
UNIT=/etc/systemd/system/aigate-egress.service
NONFT=$(mktemp -d)
for b in /usr/sbin/* /usr/bin/*; do [ "${b##*/}" = nft ] || ln -sf "$b" "$NONFT/${b##*/}"; done
out=$(PATH=$NONFT bash "$REPO/install.sh" install --mcp-user "$TEST_USER" 2>&1); rc=$?
rm -rf "$NONFT"
[ "$rc" != 0 ] && printf '%s' "$out" | grep -q -- '--no-egress' && ! printf '%s' "$out" | grep -q '1/4' && res ok "缺少 nft 時 install 停止並提示 --no-egress" || res fail "缺少 nft 時 install 沒有停止（rc=$rc）"
bash "$REPO/install.sh" install --no-egress --egress-allow 192.0.2.1 >/dev/null 2>&1 && res fail "衝突的斷網選項被接受" || res ok "拒絕衝突的斷網選項"

# 1. install（預設 gate_plus + 指定 --mcp-user）
out=$(bash "$REPO/install.sh" install --mcp-user "$TEST_USER" --yes 2>&1); rc=$?
echo "$out" | tail -12 | sed 's/^/  /'
[ "$rc" = 0 ] && res ok "install.sh install --mcp-user $TEST_USER 成功" || res fail "install.sh install --mcp-user $TEST_USER 成功（rc=$rc）"

[ -f /etc/sudoers.d/aigate-mcp ] && [ "$(stat -c '%U:%G %a' /etc/sudoers.d/aigate-mcp)" = "root:root 440" ] && visudo -cf /etc/sudoers.d/aigate-mcp >/dev/null 2>&1 \
  && res ok "/etc/sudoers.d/aigate-mcp 權限正確（root:root 440）且通過 visudo -cf" \
  || res fail "/etc/sudoers.d/aigate-mcp 權限正確（root:root 440）且通過 visudo -cf"

systemctl is-enabled --quiet aigate-egress.service && systemctl is-active --quiet aigate-egress.service && sh /opt/aigate/egress.sh --check >/dev/null 2>&1 \
  && res ok "install 預設啟用斷網與開機自動套用" || res fail "install 沒有預設啟用斷網"

# 2. 最小權限 sudoers 邊界：允許執行 MCP 指令，拒絕其他任何指令
mcp_req='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}'$'\n''{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}'$'\n'
mout=$(printf '%s' "$mcp_req" | runuser -u "$TEST_USER" -- sudo -n /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py 2>&1); mrc=$?
[ "$mrc" = 0 ] && printf '%s\n' "$mout" | grep -q '"serverInfo"' && printf '%s\n' "$mout" | grep -q '"tools"' \
  && res ok "$TEST_USER 可經 sudo -n 啟動 MCP 並完成 initialize + tools/list" \
  || res fail "$TEST_USER 可經 sudo -n 啟動 MCP 並完成 initialize + tools/list（rc=$mrc）"

# 嘗試用同一條 sudoers 執行任意指令：全部必須被拒
for badcmd in "id" "/usr/local/bin/ai-run id" "/usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py --socket /tmp/x" "/bin/sh -c id"; do
  runuser -u "$TEST_USER" -- sudo -n $badcmd >/dev/null 2>&1
  [ $? -ne 0 ] && res ok "$TEST_USER 經 sudo -n 執行越界指令被拒：$badcmd" || res fail "$TEST_USER 經 sudo -n 執行越界指令被拒：$badcmd"
done

# 拒絕把 aiagent 或 aigate 設為 --mcp-user
for badu in aiagent aigate root; do
  bash "$REPO/install.sh" install --mcp-user "$badu" --yes >/dev/null 2>&1
  [ $? -ne 0 ] && res ok "拒絕將 $badu 設為 --mcp-user" || res fail "拒絕將 $badu 設為 --mcp-user"
done

# 2b. 明確停用
bash "$REPO/install.sh" install --mcp-user "$TEST_USER" --no-egress >/dev/null 2>&1 && [ ! -e $UNIT ] && ! nft list table inet aigate_egress >/dev/null 2>&1 \
  && res ok "--no-egress 明確不安裝斷網" || res fail "--no-egress 未生效"
bash "$REPO/install.sh" doctor 2>&1 | grep -q '^WARN aiagent 斷網未啟用' && res ok "--no-egress 後 doctor 警告" || res fail "--no-egress 後 doctor 未警告"

# 3. 冪等重跑 install（已存在 /etc/sudoers.d/aigate-mcp 時不該與 setup.sh 衝突）
bash "$REPO/install.sh" install --gate gate_plus --mcp-user "$TEST_USER" --yes >/dev/null 2>&1
[ $? -eq 0 ] && res ok "已安裝 sudoers 時重跑 install.sh install 仍成功（冪等）" || res fail "已安裝 sudoers 時重跑 install.sh install 仍成功（冪等）"

systemctl is-active --quiet aigate-egress.service && [ ! -e /etc/aigate/egress.disabled ] && res ok "重裝未加 --no-egress 時恢復預設啟用" || res fail "重裝後沒有恢復斷網"
nft delete table inet aigate_egress
bash "$REPO/install.sh" doctor >/dev/null 2>&1 && res fail "斷網規則消失時 doctor 仍通過" || res ok "斷網規則消失時 doctor 預設失敗"
systemctl restart aigate-egress.service

# 4. mcp-config 輸出（含 gate 模式警告）
install -m 0755 "$REPO/install.sh" /tmp/messiahs-install.sh
mc=$(runuser -u "$TEST_USER" -- bash /tmp/messiahs-install.sh mcp-config 2>&1)
printf '%s\n' "$mc" | grep -q 'claude_desktop_config.json' && printf '%s\n' "$mc" | grep -q 'mcp.json' && printf '%s\n' "$mc" | grep -q '/usr/local/bin/ai-run' \
  && res ok "非 root 使用者可執行 mcp-config 並取得 Claude Desktop 與 Cursor 設定" \
  || res fail "非 root 使用者可執行 mcp-config 並取得 Claude Desktop 與 Cursor 設定"

gw=$(runuser -u "$TEST_USER" -- bash /tmp/messiahs-install.sh mcp-config --gate gate 2>&1)
printf '%s\n' "$gw" | grep -q '自我終結' \
  && res ok "mcp-config --gate gate 顯示自我終結警告" \
  || res fail "mcp-config --gate gate 顯示自我終結警告"

# 5. doctor（先測未啟動閘門：pass 且無 fail；再啟動閘門用 --require-running）
pkill -f "/opt/aigate/gate" 2>/dev/null || true; sleep 1
dout=$(bash "$REPO/install.sh" doctor --mcp-user "$TEST_USER" 2>&1); drc=$?
echo "$dout" | grep -E '^(FAIL|WARN|DOCTOR SUMMARY)' | sed 's/^/  /'
[ "$drc" = 0 ] && printf '%s\n' "$dout" | grep -q 'fail=0' \
  && res ok "doctor（閘門未啟動）通過且 fail=0" \
  || res fail "doctor（閘門未啟動）通過且 fail=0（rc=$drc）"

install -d -o root -g root -m 711 $D
rm -f $SOCK $D/inst.in; mkfifo -m 600 $D/inst.in
setsid sh -c "sleep 100000 > $D/inst.in" >/dev/null 2>&1 &
HP=$!
setsid /usr/local/bin/aigate-start > $D/inst-gate.out 2>&1 < $D/inst.in &
sleep 2

dout2=$(bash "$REPO/install.sh" doctor --mcp-user "$TEST_USER" --require-running 2>&1); drc2=$?
echo "$dout2" | grep -E '^(FAIL|WARN|DOCTOR SUMMARY)' | sed 's/^/  /'
[ "$drc2" = 0 ] && printf '%s\n' "$dout2" | grep -q 'warn=0 fail=0' \
  && res ok "doctor --require-running（aigate-start 啟動後）全過（warn=0，fail=0）" \
  || res fail "doctor --require-running（aigate-start 啟動後）全過（rc=$drc2）"

# 順便確認非 root 使用者經 sudoers + MCP 送到運行中閘門能實際收到回覆
creq='{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"claim","arguments":{"text":"install-test","unverified":true}}}'$'\n'
cout=$(printf '%s' "$creq" | runuser -u "$TEST_USER" -- sudo -n /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py 2>&1)
printf '%s\n' "$cout" | grep -q '【未查證】install-test' \
  && res ok "$TEST_USER 經 sudoers -> ai-run -> MCP -> socket 端對端呼叫成功" \
  || res fail "$TEST_USER 經 sudoers -> ai-run -> MCP -> socket 端對端呼叫成功（$cout）"

kill $HP 2>/dev/null || true

# 6. uninstall（預設保留 /srv/aigate，移除 sudoers / ai-run / aigate-start / /opt/aigate）
uout=$(bash "$REPO/install.sh" uninstall --yes 2>&1); urc=$?
[ "$urc" = 0 ] && [ ! -e /etc/sudoers.d/aigate-mcp ] && [ ! -e /usr/local/bin/ai-run ] && [ ! -e /usr/local/bin/aigate-start ] && [ ! -e /opt/aigate ] && [ -d /srv/aigate/log ] \
  && res ok "uninstall --yes 正確移除安裝檔並保留 /srv/aigate" \
  || res fail "uninstall --yes 正確移除安裝檔並保留 /srv/aigate（rc=$urc）"

[ ! -e $UNIT ] && [ ! -e /etc/systemd/system/multi-user.target.wants/aigate-egress.service ] && ! nft list table inet aigate_egress >/dev/null 2>&1 && [ ! -e /usr/local/bin/aigate ] \
  && res ok "uninstall 移除斷網服務、規則與 aigate 指令" || res fail "uninstall 後斷網或 aigate 指令仍殘留"

runuser -u "$TEST_USER" -- sudo -n /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py >/dev/null 2>&1
[ $? -ne 0 ] && res ok "uninstall 後 $TEST_USER 無法再經 sudo 啟動 MCP" || res fail "uninstall 後 $TEST_USER 無法再經 sudo 啟動 MCP"

# 清理測試用暫存檔
rm -f /tmp/messiahs-install.sh

echo "INSTALL SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
