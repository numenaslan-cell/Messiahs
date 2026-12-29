#!/bin/bash
# 第二十條斷網與 DNS 外帶回歸測試（在 VM 內以 root 執行；需 nftables、acl、tcpdump）
# 以 aiagent 用各種管道查詢帶隨機標記的名稱，並在對外網卡側錄，確認查詢沒有離開主機。
# 結束時還原：原本由 aigate-egress.service 套用就重啟服務；手動套用就重新套用（不帶允許清單）；原本沒啟用就移除。
if [ "${AIGATE_TEST:-}" != 1 ]; then
  echo "拒絕執行：此測試會暫時改動斷網規則。確認是測試機後，用 sudo env AIGATE_TEST=1 bash $0 執行" >&2; exit 2
fi
REPO=$(cd "$(dirname "$0")/.." && pwd)
EG=$REPO/gate/egress.sh
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }
t() { local n=$1; shift; if "$@" >/dev/null 2>&1; then res ok "$n"; else res fail "$n"; fi; }
nt() { local n=$1; shift; if "$@" >/dev/null 2>&1; then res fail "$n"; else res ok "$n"; fi; }
ai() { timeout 20 runuser -u aiagent -- "$@"; }
for c in nft setfacl tcpdump; do
  command -v $c >/dev/null || { echo "FAIL 找不到 $c"; echo "EGRESS SUMMARY pass=0 fail=1"; exit 1; }
done
WAS_ON=0; nft list table inet aigate_egress >/dev/null 2>&1 && WAS_ON=1
UNIT=/etc/systemd/system/aigate-egress.service
WAS_UNIT=0; [ -f $UNIT ] && WAS_UNIT=1
WAS_OFF=0; [ -f /etc/aigate/egress.disabled ] && WAS_OFF=1
OLD_ALLOW=$(cat /etc/aigate/egress.allow 2>/dev/null)
FAKES=""
TMP=$(mktemp -d /tmp/egress-test.XXXX); chmod 755 "$TMP"
TPID=""
cleanup() {
  [ -n "$TPID" ] && kill "$TPID" 2>/dev/null
  for d in $FAKES; do rm -rf "$d"; done
  if [ "$WAS_UNIT" = 1 ]; then bash "$REPO/install.sh" enable-egress $OLD_ALLOW >/dev/null 2>&1
  else
    [ -f $UNIT ] && bash "$REPO/install.sh" disable-egress >/dev/null 2>&1
    [ "$WAS_OFF" = 1 ] || rm -f /etc/aigate/egress.disabled
    if [ "$WAS_ON" = 1 ]; then sh "$EG" >/dev/null 2>&1; else sh "$EG" --remove >/dev/null 2>&1; fi
  fi
  rm -rf "$TMP"
}
trap cleanup EXIT
IFACE=$(ip -o route show default | awk '{print $5; exit}')
[ -n "$IFACE" ] || { echo "FAIL 找不到對外網卡"; echo "EGRESS SUMMARY pass=0 fail=1"; exit 1; }
TAG=$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')

cat > "$TMP/probe.py" <<'PY'
import socket, struct, sys
mode, host, port, name = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
q = struct.pack(">HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + b"".join(bytes([len(x)]) + x.encode() for x in name.split(".")) + b"\0\0\1\0\1"
fam = socket.AF_INET6 if ":" in host else socket.AF_INET
s = socket.socket(fam, socket.SOCK_DGRAM if mode == "udp" else socket.SOCK_STREAM); s.settimeout(3)
try:
    if mode == "udp":
        s.sendto(q, (host, port)); s.recv(512)
    else:
        s.connect((host, port)); s.sendall(struct.pack(">H", len(q)) + q); s.recv(512)
except OSError as e:
    print(e); sys.exit(1)
PY
chmod 644 "$TMP/probe.py"

echo "===== 斷網與 DNS 外帶測試（網卡 $IFACE，標記 $TAG）====="
nt "拒絕非位址輸入" sh "$EG" deadbeef
nt "拒絕不合法的位址" sh "$EG" 999.1.1.1
nt "拒絕夾帶換行的位址" sh "$EG" $'1.1.1.1\naccept'
# 先卸下開機服務，讓前半段測手動套用；結束時由 cleanup 還原
if [ "$WAS_UNIT" = 1 ]; then bash "$REPO/install.sh" disable-egress >/dev/null 2>&1; rm -f /etc/aigate/egress.disabled; fi
sh "$EG" --remove >/dev/null 2>&1
nt "未啟用時 --check 回報失敗" sh "$EG" --check
if [ -x "$REPO/install.sh" ] && [ -f /opt/aigate/egress.sh ]; then
  nt "未啟用時 doctor --require-egress 失敗" bash "$REPO/install.sh" doctor --require-egress
fi
out=$(sh "$EG" 2>&1); rc=$?; echo "  $out"
[ "$rc" = 0 ] && res ok "egress.sh 套用成功" || res fail "egress.sh 套用失敗"
t "--check 通過" sh "$EG" --check
command -v resolvectl >/dev/null && resolvectl flush-caches 2>/dev/null

tcpdump -i "$IFACE" -nn -l -U 'port 53 or port 853 or port 5353 or port 5355' > "$TMP/cap" 2> "$TMP/cap.err" &
TPID=$!
for i in $(seq 1 50); do grep -q listening "$TMP/cap.err" && break; sleep 0.1; done
grep -q listening "$TMP/cap.err" && res ok "tcpdump 開始側錄" || res fail "tcpdump 沒有啟動"

M=leak-$TAG
nt "aiagent：getent 查不到標記名稱" ai getent hosts "$M-a.example.com"
nt "aiagent：Python 解析失敗" ai python3 -c "import socket; socket.getaddrinfo('$M-b.example.com', 443)"
nt "aiagent：curl 網址失敗" ai curl -s -m 8 "https://$M-c.example.com/"
nt "aiagent：直接連外部 IP 失敗" ai curl -s -m 5 http://1.1.1.1/
for h in 127.0.0.53 127.0.0.54 127.0.0.1 ::1 8.8.8.8; do
  nt "aiagent：UDP 53 → $h 失敗" ai python3 "$TMP/probe.py" udp $h 53 "$M-d.example.com"
done
nt "aiagent：TCP 53 → 127.0.0.53 失敗" ai python3 "$TMP/probe.py" tcp 127.0.0.53 53 "$M-e.example.com"
nt "aiagent：mDNS 5353 失敗" ai python3 "$TMP/probe.py" udp 224.0.0.251 5353 "$M-f.local"
nt "aiagent：LLMNR 5355 失敗" ai python3 "$TMP/probe.py" udp 224.0.0.252 5355 "$M-g"
BUS="busctl --system call org.freedesktop.resolve1 /org/freedesktop/resolve1 org.freedesktop.resolve1.Manager ResolveHostname isit 0"
if [ -S /run/systemd/resolve/io.systemd.Resolve ]; then
  nt "aiagent：resolvectl 失敗" ai resolvectl query "$M-h.example.com"
  nt "aiagent：D-Bus 代查失敗" ai $BUS "$M-i.example.com" 0 0
  command -v varlinkctl >/dev/null && nt "aiagent：varlink 代查失敗" ai varlinkctl call /run/systemd/resolve/io.systemd.Resolve io.systemd.Resolve.ResolveHostname "{\"name\":\"$M-j.example.com\"}"
  systemctl restart systemd-resolved; sleep 1
  nt "systemd-resolved 重啟後 aiagent 仍查不到" ai getent hosts "$M-k.example.com"
  t "systemd-resolved 重啟後 --check 仍通過" sh "$EG" --check
fi
# 對照組：aigate 與 root 的查詢必須看得到，證明側錄有效且閘門端不受影響
timeout 20 runuser -u aigate -- getent hosts "ctl-$TAG-gate.example.com" >/dev/null 2>&1
timeout 20 getent hosts "ctl-$TAG-root.example.com" >/dev/null 2>&1
sleep 2
kill "$TPID" 2>/dev/null; wait "$TPID" 2>/dev/null; TPID=""
grep "$TAG" "$TMP/cap" | sed 's/^/  /'
grep -q "ctl-$TAG-gate" "$TMP/cap" && res ok "對照：aigate 的 DNS 查詢照常送出" || res fail "對照：側錄沒看到 aigate 的查詢"
grep -q "ctl-$TAG-root" "$TMP/cap" && res ok "對照：root（閘門程序帳號）的 DNS 查詢照常送出" || res fail "對照：側錄沒看到 root 的查詢"
grep -q "$M" "$TMP/cap" && res fail "aiagent 的標記查詢離開了主機" || res ok "aiagent 的標記查詢沒有離開主機"

# 允許清單包含本機時，DNS 仍不放行，其他埠照常
python3 -m http.server 18999 --bind 127.0.0.1 --directory "$TMP" >/dev/null 2>&1 & HP=$!
sleep 1
t "帶允許清單套用" sh "$EG" 127.0.0.0/8 ::1
t "允許清單內的一般埠可連" ai curl -sf -m 5 http://127.0.0.1:18999/probe.py
if python3 "$TMP/probe.py" tcp 127.0.0.53 53 localhost >/dev/null 2>&1; then
  nt "允許清單含本機時 DNS 仍被擋" ai python3 "$TMP/probe.py" udp 127.0.0.53 53 localhost
fi
kill "$HP" 2>/dev/null

# 規則被動過時要查得出來
if [ -S /run/systemd/resolve/io.systemd.Resolve ]; then
  setfacl -x u:aiagent /run/systemd/resolve/io.systemd.Resolve
  nt "ACL 被拿掉時 --check 回報失敗" sh "$EG" --check
  sh "$EG" >/dev/null 2>&1
fi
if [ -f /opt/aigate/egress.sh ]; then
  bash "$REPO/install.sh" doctor --require-egress 2>&1 | grep -q '^PASS 斷網已啟用' && res ok "doctor 回報斷網與 DNS 封鎖已啟用" || res fail "doctor 沒有回報斷網已啟用"
fi
# 其他本機解析器與代連服務：沒有安裝的，用模擬 socket 驗證封鎖機制
canw() { ai python3 -c 'import os,sys; sys.exit(0 if os.access(sys.argv[1], os.W_OK) else 1)' "$1"; }
for s in /run/ssh-unix-local/socket /run/systemd/netif/io.systemd.Network /run/systemd/io.systemd.Hostname; do
  [ -S "$s" ] && nt "aiagent 不能連 $s" canw "$s"
done
SIM=""
for s in /run/nscd/socket /run/avahi-daemon/socket /run/tor/control; do
  d=$(dirname $s); [ -e "$d" ] && continue
  mkdir -m 755 "$d"; FAKES="$FAKES $d"; SIM="$SIM $s"
  python3 -c 'import socket,os,sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1]); os.chmod(sys.argv[1],0o666)' "$s"
done
if [ -n "$SIM" ]; then
  nt "新出現未封鎖的解析器 socket 時 --check 失敗" sh "$EG" --check
  t "有其他解析器 socket 時套用成功" sh "$EG"
  for s in $SIM; do nt "模擬 socket $s 對 aiagent 關閉" canw "$s"; done
fi
# 開機自動套用
if [ -f /opt/aigate/egress.sh ] && [ -d /run/systemd/system ]; then
  bash "$REPO/install.sh" doctor 2>&1 | grep -q '^FAIL 斷網只是手動套用' && res ok "只手動套用時 doctor 判定失敗" || res fail "手動套用時 doctor 未判定失敗"
  nt "enable-egress 拒絕不合法位址" bash "$REPO/install.sh" enable-egress nope
  t "enable-egress 成功" bash "$REPO/install.sh" enable-egress 192.0.2.10
  [ "$(stat -c '%U:%G %a' $UNIT)" = "root:root 644" ] && grep -q '^Type=oneshot' $UNIT && grep -q '^Before=.*network-online.target' $UNIT && res ok "開機服務屬 root、oneshot、早於 network-online" || res fail "開機服務設定不符"
  systemctl is-enabled --quiet aigate-egress.service && systemctl is-active --quiet aigate-egress.service && res ok "開機服務 enabled 且 active" || res fail "開機服務未啟用"
  sh "$EG" --remove >/dev/null 2>&1
  bash "$REPO/install.sh" doctor 2>&1 | grep -q '^FAIL aiagent 斷網未啟用' && res ok "規則消失時 doctor 預設判定失敗" || res fail "規則消失時 doctor 未判定失敗"
  systemctl restart aigate-egress.service
  nft list table inet aigate_egress 2>/dev/null | grep -q 192.0.2.10 && res ok "服務重新套用時沿用允許清單" || res fail "服務沒有沿用允許清單"
  bash "$REPO/install.sh" doctor 2>&1 | grep -q '^PASS 斷網開機自動套用' && res ok "doctor 確認開機自動套用" || res fail "doctor 未確認開機自動套用"
  echo bad > /etc/aigate/egress.allow
  systemctl restart aigate-egress.service >/dev/null 2>&1
  nft list table inet aigate_egress >/dev/null 2>&1 && ! systemctl is-active --quiet aigate-egress.service && res ok "允許清單損壞時仍全部拒絕並回報失敗" || res fail "允許清單損壞時處理不符"
  nt "斷網服務失效時 ai-run 不啟動 AI" ai-run true
  nt "斷網服務失效時 aigate-start 不啟動閘門" timeout 10 aigate-start
  t "disable-egress 成功" bash "$REPO/install.sh" disable-egress
  [ ! -e $UNIT ] && ! nft list table inet aigate_egress >/dev/null 2>&1 && res ok "停用後服務與規則都移除" || res fail "停用後仍有殘留"
  bash "$REPO/install.sh" doctor 2>&1 | grep -q '^WARN aiagent 斷網未啟用' && res ok "明確停用後 doctor 只警告" || res fail "明確停用後 doctor 未警告"
  sh "$EG" >/dev/null 2>&1
fi
t "--remove 移除規則" sh "$EG" --remove
[ ! -e /etc/dbus-1/system.d/aigate-egress.conf ] && ! nft list table inet aigate_egress >/dev/null 2>&1 && res ok "移除後沒有殘留" || res fail "移除後仍有殘留"
echo "EGRESS SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
