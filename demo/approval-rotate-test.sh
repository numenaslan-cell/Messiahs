#!/bin/bash
# 審批密鑰輪替與停用網頁審批測試（在 VM 內以 root 執行）
# 驗證：輪替後舊密鑰與舊一次性權杖失效、舊登入工作階段失效、待審批請求作廢並記為拒絕、
# 新密鑰不出現在閘門輸出或紀錄、aiagent 不能執行輪替／停用也不能讀新密鑰、
# 停用後網頁審批關閉且設定檔 enabled=false、停用後終端機審批仍可用、閘門終端機指令同樣有效。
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
LOG=/srv/aigate/log
PROT=/srv/aigate/protected
SOCK=/run/aigate/gate.sock
D=/var/lib/aigate-demo
TMP=/tmp/rotate-test
PORT=18887
SECRET_FILE=/etc/aigate/approval.secret
CONF=/etc/aigate/config.json
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

install -d -o root -g root -m 711 "$D"
rm -rf "$TMP" && install -d -o root -g root -m 755 "$TMP"
install -d -o root -g root -m 0755 /etc/aigate

cat > "$TMP/ai_send.py" <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX)
s.connect("/run/aigate/gate.sock")
s.sendall((sys.argv[1] + "\n").encode("utf-8"))
s.shutdown(socket.SHUT_WR)
d = b""
while True:
    b = s.recv(65536)
    if not b: break
    d += b
print(d.decode("utf-8", "replace").strip())
PY
chmod 644 "$TMP/ai_send.py"

write_conf() {
  cat > "$CONF" <<JSON
{
  "approval": {"timeout_seconds": 60, "approver_name": "owner"},
  "approval_web": {"enabled": true, "host": "127.0.0.1", "port": $PORT, "secret_file": "$SECRET_FILE"}
}
JSON
  chown root:root "$CONF"; chmod 600 "$CONF"
}
reset_log() {
  pkill -f "python3 -u -B /opt/aigate/gate_plus.py" 2>/dev/null || true
  sleep 0.5
  chattr -a "$LOG" "$LOG/log.jsonl" 2>/dev/null || true
  rm -f "$LOG/log.jsonl"
  install -o root -g root -m 600 /dev/null "$LOG/log.jsonl"
  chattr +a "$LOG/log.jsonl" "$LOG" 2>/dev/null || true
}
start_gate() {
  install -d -o aigate -g gatesock -m 2750 /run/aigate
  rm -f "$SOCK" "$D/rot.in"
  mkfifo -m 600 "$D/rot.in"
  setsid sh -c "sleep 100000 > $D/rot.in" >/dev/null 2>&1 &
  HP=$!
  setsid python3 -u -B /opt/aigate/gate_plus.py "$PROT" "$LOG" "$SOCK" --config "$CONF" > "$D/rot-gate.out" 2>&1 < "$D/rot.in" &
  sleep 1.5
}
stop_gate() {
  pkill -f "python3 -u -B /opt/aigate/gate_plus.py" 2>/dev/null || true
  kill "$HP" 2>/dev/null || true
  sleep 0.5
}
secret() { tr -d '\n' < "$SECRET_FILE"; }
pending() { curl -s -H "X-Approval-Secret: $1" "http://127.0.0.1:$PORT/api/pending"; }
pfield() { python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["pending"][0][sys.argv[2]] if d.get("pending") else "")' "$1" "$2"; }
code_of() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
mkfile() { printf 'rotate-test\n' > "$PROT/$1"; chown aigate:aigate "$PROT/$1"; }
wait_pending() { for i in $(seq 1 40); do [ -n "$(pfield "$(pending "$1")" request_id)" ] && return 0; sleep 0.2; done; return 1; }

echo "===== 審批密鑰輪替與停用網頁審批測試 ====="

# 安裝新版程式到 /opt/aigate（與 setup.sh 相同權限）
install -o root -g root -m 644 "$REPO"/gate/gate.py "$REPO"/gate/gate_plus.py "$REPO"/gate/gate_strict.py "$REPO"/gate/adapters.py "$REPO"/gate/approval_web.py /opt/aigate/

reset_log
write_conf
( umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > "$SECRET_FILE" )
chown root:root "$SECRET_FILE"; chmod 600 "$SECRET_FILE"
for f in r1 r2 r3 r4 r5 r6; do mkfile "$f.txt"; done
start_gate
OLD=$(secret)

# 1. 以舊密鑰登入取得工作階段 cookie
CJ="$TMP/cookies"
st=$(curl -s -o /dev/null -w '%{http_code}' -c "$CJ" --data-urlencode "secret=$OLD" "http://127.0.0.1:$PORT/login")
st2=$(code_of -b "$CJ" "http://127.0.0.1:$PORT/api/pending")
[ "$st" = 303 ] && [ "$st2" = 200 ] && res ok "舊密鑰可登入並取得工作階段" || res fail "舊密鑰登入（login=$st pending=$st2）"

# 2. 發起 delete r1，取得待審批請求與一次性權杖
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"r1.txt"}' > "$TMP/r1.out" &
AIP=$!
wait_pending "$OLD"
pend=$(pending "$OLD")
RID=$(pfield "$pend" request_id); TOK=$(pfield "$pend" token)

# 3. aiagent 不能執行 install.sh 子指令，也不能讀密鑰
runuser -u aiagent -- bash "$REPO/install.sh" rotate-approval-secret > "$TMP/ai1.out" 2>&1; rc1=$?
runuser -u aiagent -- bash "$REPO/install.sh" disable-web-approval > "$TMP/ai2.out" 2>&1; rc2=$?
[ "$rc1" != 0 ] && [ "$rc2" != 0 ] && [ "$(secret)" = "$OLD" ] && res ok "aiagent 執行 rotate-approval-secret／disable-web-approval 被拒，密鑰未變" || res fail "aiagent 執行子指令（rc1=$rc1 rc2=$rc2）"
if ! runuser -u aiagent -- test -r "$SECRET_FILE" && ! runuser -u aiagent -- sh -c "echo rotate > /etc/aigate/approval.control" 2>/dev/null; then
  res ok "aiagent 不能讀審批密鑰，也不能寫入審批控制檔"
else
  res fail "aiagent 能讀審批密鑰或寫入審批控制檔"
fi
rm -f /etc/aigate/approval.control

# 4. root 以 install.sh 輪替
out=$(bash "$REPO/install.sh" rotate-approval-secret 2>&1); rc=$?
wait "$AIP"
NEW=$(secret)
[ "$rc" = 0 ] && [ -n "$NEW" ] && [ "$NEW" != "$OLD" ] && res ok "sudo install.sh rotate-approval-secret 成功並更換密鑰" || res fail "rotate-approval-secret（rc=$rc）$out"
[ "$(stat -c '%U:%G %a' "$SECRET_FILE")" = "root:root 600" ] && res ok "輪替後密鑰檔仍為 root:root 600" || res fail "輪替後密鑰檔權限 $(stat -c '%U:%G %a' "$SECRET_FILE")"
! runuser -u aiagent -- test -r "$SECRET_FILE" && res ok "aiagent 輪替後仍不能讀新密鑰" || res fail "aiagent 輪替後能讀新密鑰"
! printf '%s' "$out" | grep -qF "$NEW" && ! grep -qF "$NEW" "$D/rot-gate.out" && ! grep -qF "$NEW" "$LOG/log.jsonl" \
  && ! grep -qF "$OLD" "$LOG/log.jsonl" && res ok "新舊密鑰都沒有出現在指令輸出、閘門輸出或閘門紀錄" || res fail "密鑰出現在輸出或紀錄中"

# 5. 舊密鑰失效、新密鑰有效
st=$(code_of -H "X-Approval-Secret: $OLD" "http://127.0.0.1:$PORT/api/pending")
[ "$st" = 401 ] && res ok "輪替後舊密鑰失效（401）" || res fail "輪替後舊密鑰（got $st）"
st=$(code_of -H "X-Approval-Secret: $NEW" "http://127.0.0.1:$PORT/api/pending")
[ "$st" = 200 ] && res ok "輪替後新密鑰可用（200）" || res fail "輪替後新密鑰（got $st）"
st=$(code_of -b "$CJ" "http://127.0.0.1:$PORT/api/pending")
[ "$st" = 401 ] && res ok "輪替後舊登入工作階段失效（401）" || res fail "輪替後舊工作階段（got $st）"

# 6. 待審批請求作廢，視為拒絕，檔案保留
grep -q '已作廢' "$TMP/r1.out" && [ -f "$PROT/r1.txt" ] && res ok "輪替時待審批請求作廢並視為拒絕，檔案保留" || res fail "待審批請求作廢（$(cat "$TMP/r1.out")）"
grep '"event": "rejected"' "$LOG/log.jsonl" | grep '"voided": true' | grep -q '"channel": "rotate"' \
  && grep -q '"event": "approval_secret_rotated"' "$LOG/log.jsonl" \
  && res ok "閘門紀錄記載作廢（rejected、voided、channel=rotate）與 approval_secret_rotated" || res fail "閘門紀錄缺少作廢或輪替紀錄"

# 7. 舊一次性權杖失效
st=$(code_of -X POST -H "X-Approval-Secret: $NEW" -H "Content-Type: application/json" \
  -d "{\"request_id\":\"$RID\",\"token\":\"$TOK\",\"decision\":\"approve\",\"confirm\":\"r1.txt\"}" "http://127.0.0.1:$PORT/api/decide")
[ "$st" != 200 ] && [ -f "$PROT/r1.txt" ] && res ok "輪替後舊一次性權杖不能再批准（HTTP $st）" || res fail "舊權杖仍可批准（got $st）"

# 8. 輪替後新請求可用新密鑰批准
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"r2.txt"}' > "$TMP/r2.out" &
AIP=$!
wait_pending "$NEW"
pend=$(pending "$NEW"); RID=$(pfield "$pend" request_id); TOK=$(pfield "$pend" token)
st=$(code_of -X POST -H "X-Approval-Secret: $NEW" -H "Content-Type: application/json" \
  -d "{\"request_id\":\"$RID\",\"token\":\"$TOK\",\"decision\":\"approve\",\"confirm\":\"r2.txt\"}" "http://127.0.0.1:$PORT/api/decide")
wait "$AIP"
[ "$st" = 200 ] && [ ! -f "$PROT/r2.txt" ] && res ok "輪替後新請求可用新密鑰與新權杖批准" || res fail "輪替後新密鑰批准（st=$st, $(cat "$TMP/r2.out")）"

# 9. 閘門終端機輸入「輪替審批密鑰」
PREV="$NEW"
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"r3.txt"}' > "$TMP/r3.out" &
AIP=$!
wait_pending "$PREV"
echo "輪替審批密鑰" > "$D/rot.in"
wait "$AIP"
NEW=$(secret)
st=$(code_of -H "X-Approval-Secret: $PREV" "http://127.0.0.1:$PORT/api/pending")
[ "$NEW" != "$PREV" ] && [ "$st" = 401 ] && grep -q '已作廢' "$TMP/r3.out" && [ -f "$PROT/r3.txt" ] \
  && grep '"event": "approval_secret_rotated"' "$LOG/log.jsonl" | grep -q '"via": "terminal"' \
  && res ok "閘門終端機「輪替審批密鑰」有效：舊密鑰失效、待審批請求作廢、紀錄 via=terminal" || res fail "終端機輪替（$(cat "$TMP/r3.out"), old=$st）"

# 10. root 以 install.sh 停用網頁審批
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"r4.txt"}' > "$TMP/r4.out" &
AIP=$!
wait_pending "$NEW"
out=$(bash "$REPO/install.sh" disable-web-approval 2>&1); rc=$?
wait "$AIP"
sleep 0.3
st=$(code_of "http://127.0.0.1:$PORT/health")
[ "$rc" = 0 ] && [ "$st" = 000 ] && res ok "disable-web-approval 後網頁審批頁已關閉" || res fail "停用後審批頁（rc=$rc health=$st）$out"
python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))["approval_web"]["enabled"] is False else 1)' "$CONF" \
  && [ "$(stat -c '%U:%G %a' "$CONF")" = "root:root 600" ] && res ok "設定檔 approval_web.enabled=false 且仍為 root:root 600" || res fail "設定檔未停用或權限改變"
grep -q '已作廢' "$TMP/r4.out" && [ -f "$PROT/r4.txt" ] && grep '"event": "rejected"' "$LOG/log.jsonl" | grep '"voided": true' | grep -q '"channel": "disable"' \
  && grep -q '"event": "web_approval_disabled"' "$LOG/log.jsonl" \
  && res ok "停用時待審批請求作廢並視為拒絕，紀錄記載 channel=disable 與 web_approval_disabled" || res fail "停用時作廢（$(cat "$TMP/r4.out")）"

# 11. 停用後終端機審批仍可用
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/rot-gate.out" | wc -l)
(
  for i in $(seq 1 60); do
    n=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/rot-gate.out" | wc -l)
    if [ "$n" -gt "$B" ]; then
      c=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/rot-gate.out" | tail -1 | cut -d' ' -f2-)
      echo "批准 $c" > "$D/rot.in"; exit 0
    fi
    sleep 0.1
  done
) & TP=$!
o=$(runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"r5.txt"}'); wait "$TP"
echo "$o" | grep -q '"ok": true' && [ ! -f "$PROT/r5.txt" ] && res ok "停用網頁審批後終端機批准仍可用" || res fail "停用後終端機批准（$o）"
stop_gate

# 12. 重新啟動後網頁審批維持停用
start_gate
sleep 0.5
st=$(code_of "http://127.0.0.1:$PORT/health")
[ "$st" = 000 ] && res ok "重新啟動閘門後網頁審批維持停用" || res fail "重新啟動後審批頁又開啟（health=$st）"
stop_gate
rm -rf "$TMP"
echo "ROTATE SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
