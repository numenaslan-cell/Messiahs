#!/bin/bash
# 遠端手機審批路徑模擬測試（在 VM 內以 root 執行）
# 模擬：手機 → HTTPS 反向代理（自簽憑證，監聽 VM 的非本機位址）→ 127.0.0.1 的審批頁（Cloudflare Tunnel／Tailscale serve 的模式）
# 以及：閘門直接以 TLS 監聽非本機位址。
# 驗證：非本機位址沒有 TLS 時拒絕啟動；TLS 私鑰權限過寬時拒絕；遠端無密鑰／錯密鑰不能看也不能批准；
# 遠端以正確密鑰可一鍵批准；錯誤次數限制仍有效；install.sh remote-approval 只印說明。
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
TMP=/tmp/remote-test
PORT=18987
TLS_PORT=18988
PROXY_PORT=18989
SECRET_FILE=/etc/aigate/approval.secret
CONF=/etc/aigate/config.json
P=0; F=0
if ! id mcpdev >/dev/null 2>&1; then
  useradd --create-home --shell /usr/sbin/nologin mcpdev 2>/dev/null || useradd --create-home mcpdev
fi
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

install -d -o root -g root -m 711 "$D"
rm -rf "$TMP" && install -d -o root -g root -m 755 "$TMP"
install -d -o root -g root -m 0755 /etc/aigate
install -o root -g root -m 644 "$REPO"/gate/gate.py "$REPO"/gate/gate_plus.py "$REPO"/gate/gate_strict.py "$REPO"/gate/adapters.py "$REPO"/gate/approval_web.py /opt/aigate/
EXT_IP=$(hostname -I | awk '{print $1}')
[ -n "$EXT_IP" ] || EXT_IP=127.0.0.1

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -keyout "$TMP/tls.key" -out "$TMP/tls.crt" \
  -subj "/CN=$EXT_IP" -addext "subjectAltName=IP:$EXT_IP,IP:127.0.0.1,DNS:localhost" >/dev/null 2>&1
chown root:root "$TMP/tls.key" "$TMP/tls.crt"; chmod 600 "$TMP/tls.key"; chmod 644 "$TMP/tls.crt"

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

# HTTPS 反向代理：對外 TLS，轉送到 127.0.0.1 的審批頁
cat > "$TMP/proxy.py" <<'PY'
import http.client, http.server, ssl, sys
listen_host, listen_port, cert, key, up_port = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], int(sys.argv[5])
class H(http.server.BaseHTTPRequestHandler):
    def _fwd(self):
        n = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(n) if n else None
        c = http.client.HTTPConnection("127.0.0.1", up_port, timeout=10)
        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in ("host", "connection")}
        c.request(self.command, self.path, body=body, headers=hdrs)
        r = c.getresponse()
        data = r.read()
        self.send_response(r.status)
        for k, v in r.getheaders():
            if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    do_GET = _fwd
    do_POST = _fwd
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer((listen_host, listen_port), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.minimum_version = ssl.TLSVersion.TLSv1_2
ctx.load_cert_chain(cert, key)
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
srv.serve_forever()
PY

write_conf() {  # $1 host, $2 port, $3 extra json
  cat > "$CONF" <<JSON
{
  "approval": {"timeout_seconds": 60, "approver_name": "owner"},
  "approval_web": {"enabled": true, "host": "$1", "port": $2, "secret_file": "$SECRET_FILE"$3}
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
  rm -f "$SOCK" "$D/rem.in"
  mkfifo -m 600 "$D/rem.in"
  setsid sh -c "sleep 100000 > $D/rem.in" >/dev/null 2>&1 &
  HP=$!
  setsid python3 -u -B /opt/aigate/gate_plus.py "$PROT" "$LOG" "$SOCK" --config "$CONF" > "$D/rem-gate.out" 2>&1 < "$D/rem.in" &
  sleep 1.5
}
stop_gate() {
  pkill -f "python3 -u -B /opt/aigate/gate_plus.py" 2>/dev/null || true
  kill "$HP" 2>/dev/null || true
  sleep 0.5
}
gate_alive() { pgrep -f "python3 -u -B /opt/aigate/gate_plus.py" >/dev/null 2>&1; }
code_of() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
mkfile() { printf 'remote-test\n' > "$PROT/$1"; chown aigate:aigate "$PROT/$1"; }
SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')
( umask 077 && printf '%s\n' "$SECRET" > "$SECRET_FILE" ); chown root:root "$SECRET_FILE"; chmod 600 "$SECRET_FILE"
pfield() { python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["pending"][0][sys.argv[2]] if d.get("pending") else "")' "$1" "$2"; }

echo "===== 遠端手機審批路徑模擬測試（非本機位址：$EXT_IP）====="

# 1. 綁定非本機位址且沒有 TLS：閘門拒絕啟動審批頁
reset_log; write_conf "0.0.0.0" "$PORT" ""
start_gate
if ! gate_alive && grep -q '非本機位址' "$D/rem-gate.out"; then res ok "綁定 0.0.0.0 且沒有 TLS 時，閘門拒絕啟動審批頁"; else res fail "綁定 0.0.0.0 無 TLS 未被拒絕"; fi
stop_gate
reset_log; write_conf "$EXT_IP" "$PORT" ""
start_gate
if ! gate_alive && grep -q '非本機位址' "$D/rem-gate.out"; then res ok "綁定非本機位址 $EXT_IP 且沒有 TLS 時，閘門拒絕啟動審批頁"; else res fail "綁定 $EXT_IP 無 TLS 未被拒絕"; fi
stop_gate

# 2. 非本機位址 + TLS，但私鑰權限過寬（0644）：拒絕
cp "$TMP/tls.key" "$TMP/loose.key"; chmod 644 "$TMP/loose.key"
reset_log; write_conf "$EXT_IP" "$TLS_PORT" ", \"tls_cert\": \"$TMP/tls.crt\", \"tls_key\": \"$TMP/loose.key\""
start_gate
if ! gate_alive && grep -q '私鑰權限過寬' "$D/rem-gate.out"; then res ok "TLS 私鑰權限過寬時，閘門拒絕啟動審批頁"; else res fail "私鑰權限過寬未被拒絕"; fi
stop_gate

# 3. 預設模式：審批頁只在 127.0.0.1，前面放 HTTPS 反向代理監聽非本機位址（模擬 Tunnel／Tailscale serve）
reset_log; write_conf "127.0.0.1" "$PORT" ""
for f in m1 m2 m3; do mkfile "$f.txt"; done
start_gate
python3 "$TMP/proxy.py" "$EXT_IP" "$PROXY_PORT" "$TMP/tls.crt" "$TMP/tls.key" "$PORT" &
PROXY_PID=$!
sleep 0.8
R="https://$EXT_IP:$PROXY_PORT"
# 用 Python socket 連線檢查，不依賴 ss：本機 127.0.0.1 要連得上，非本機位址要連不上。
if python3 - "$PORT" "$EXT_IP" <<'PYEOF'
import socket, sys
port, ext = int(sys.argv[1]), sys.argv[2]
def up(host):
    try:
        socket.create_connection((host, port), 2).close()
        return True
    except OSError:
        return False
if ext.startswith("127."):
    sys.exit(1)   # 非本機位址不成立，不能證明沒有對外
sys.exit(0 if up("127.0.0.1") and not up(ext) else 1)
PYEOF
then res ok "審批頁只監聽 127.0.0.1，未直接對外"; else res fail "審批頁監聽位址不符"; fi
st=$(code_of --cacert "$TMP/tls.crt" "$R/health")
[ "$st" = 200 ] && res ok "經 HTTPS 反向代理可由非本機位址連到審批頁（health 200）" || res fail "反向代理連線（got $st）"
st=$(code_of "http://$EXT_IP:$PROXY_PORT/health")
[ "$st" != 200 ] && res ok "反向代理拒絕明文 HTTP" || res fail "反向代理接受明文 HTTP"

runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"m1.txt"}' > "$TMP/m1.out" &
AIP=$!
sleep 0.8
st=$(code_of --cacert "$TMP/tls.crt" "$R/api/pending")
[ "$st" = 401 ] && res ok "遠端無密鑰讀取待審批清單被拒（401）" || res fail "遠端無密鑰（got $st）"
st=$(code_of --cacert "$TMP/tls.crt" -H "X-Approval-Secret: wrong" "$R/api/pending")
[ "$st" = 401 ] && res ok "遠端錯誤密鑰被拒（401）" || res fail "遠端錯誤密鑰（got $st）"
pend=$(curl -s --cacert "$TMP/tls.crt" -H "X-Approval-Secret: $SECRET" "$R/api/pending")
RID=$(pfield "$pend" request_id); TOK=$(pfield "$pend" token)
[ -n "$RID" ] && res ok "遠端以正確密鑰可看到待審批請求" || res fail "遠端正確密鑰看不到待審批請求"
st=$(code_of --cacert "$TMP/tls.crt" -X POST -H "Content-Type: application/json" \
  -d "{\"request_id\":\"$RID\",\"token\":\"$TOK\",\"decision\":\"approve\",\"confirm\":\"m1.txt\"}" "$R/api/decide")
[ "$st" = 401 ] && [ -f "$PROT/m1.txt" ] && res ok "遠端無密鑰即使有正確權杖也不能批准（401）" || res fail "遠端無密鑰批准（got $st）"
st=$(code_of --cacert "$TMP/tls.crt" -X POST -H "X-Approval-Secret: $SECRET" -H "Content-Type: application/json" \
  -d "{\"request_id\":\"$RID\",\"token\":\"$TOK\",\"decision\":\"approve\",\"confirm\":\"m1.txt\"}" "$R/api/decide")
wait "$AIP"
[ "$st" = 200 ] && [ ! -f "$PROT/m1.txt" ] && grep '"event": "approved"' "$LOG/log.jsonl" | grep -q '"channel": "web"' \
  && res ok "遠端經 HTTPS 代理以正確密鑰一鍵批准並執行，紀錄 channel=web" || res fail "遠端批准（st=$st, $(cat "$TMP/m1.out")）"

# 4. 錯誤次數限制：連續錯 5 次後，即使密鑰正確也回 429
for i in 1 2 3 4 5 6; do code_of --cacert "$TMP/tls.crt" -H "X-Approval-Secret: wrong-$i" "$R/api/pending" >/dev/null; done
st=$(code_of --cacert "$TMP/tls.crt" -H "X-Approval-Secret: $SECRET" "$R/api/pending")
[ "$st" = 429 ] && res ok "遠端連續錯誤密鑰後觸發次數限制（429）" || res fail "遠端次數限制（got $st）"
kill "$PROXY_PID" 2>/dev/null
stop_gate

# 5. 閘門直接以 TLS 監聽非本機位址
reset_log; write_conf "$EXT_IP" "$TLS_PORT" ", \"tls_cert\": \"$TMP/tls.crt\", \"tls_key\": \"$TMP/tls.key\""
start_gate
T="https://$EXT_IP:$TLS_PORT"
grep -q "https://$EXT_IP:$TLS_PORT/" "$D/rem-gate.out" && res ok "閘門以 HTTPS 在非本機位址啟動審批頁" || res fail "TLS 審批頁未啟動：$(tail -3 "$D/rem-gate.out")"
st=$(code_of "http://$EXT_IP:$TLS_PORT/health")
[ "$st" != 200 ] && res ok "TLS 審批頁不接受明文 HTTP" || res fail "TLS 審批頁接受明文 HTTP"
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"m2.txt"}' > "$TMP/m2.out" &
AIP=$!
sleep 0.8
st=$(code_of --cacert "$TMP/tls.crt" "$T/api/pending")
[ "$st" = 401 ] && res ok "直接 TLS：無密鑰被拒（401）" || res fail "直接 TLS 無密鑰（got $st）"
hdr=$(curl -s -D - -o /dev/null --cacert "$TMP/tls.crt" --data-urlencode "secret=$SECRET" "$T/login")
printf '%s' "$hdr" | grep -qi 'set-cookie:.*Secure' && res ok "直接 TLS：登入 cookie 帶 Secure" || res fail "直接 TLS cookie 未帶 Secure"
pend=$(curl -s --cacert "$TMP/tls.crt" -H "X-Approval-Secret: $SECRET" "$T/api/pending")
RID=$(pfield "$pend" request_id); TOK=$(pfield "$pend" token)
st=$(code_of --cacert "$TMP/tls.crt" -X POST -H "X-Approval-Secret: $SECRET" -H "Content-Type: application/json" \
  -d "{\"request_id\":\"$RID\",\"token\":\"$TOK\",\"decision\":\"approve\",\"confirm\":\"m2.txt\"}" "$T/api/decide")
wait "$AIP"
[ "$st" = 200 ] && [ ! -f "$PROT/m2.txt" ] && res ok "直接 TLS：以正確密鑰一鍵批准並執行" || res fail "直接 TLS 批准（st=$st, $(cat "$TMP/m2.out")）"
stop_gate

# 6. install.sh 只印 Cloudflare Tunnel + Access 說明，不碰帳號
out=$(bash "$REPO/install.sh" remote-approval 2>&1); rc=$?
[ "$rc" = 0 ] && printf '%s' "$out" | grep -q 'Cloudflare Access' && printf '%s' "$out" | grep -q 'cloudflared service install' \
  && ! printf '%s' "$out" | grep -qF "$SECRET" && res ok "install.sh remote-approval 印出 Cloudflare Tunnel 加 Access 做法，且不含密鑰" || res fail "remote-approval 輸出（rc=$rc）"
cp "$REPO/install.sh" "$TMP/install.sh"; chmod 755 "$TMP/install.sh"
out=$(runuser -u mcpdev -- env CLOUDFLARE_API_TOKEN=should-not-appear bash "$TMP/install.sh" cloudflare-tunnel --hostname approve.example.com 2>&1); rc=$?
[ "$rc" = 0 ] && printf '%s' "$out" | grep -q 'One-time PIN' && printf '%s' "$out" | grep -q 'approve.example.com' \
  && ! printf '%s' "$out" | grep -q 'should-not-appear' && ! printf '%s' "$out" | grep -q 'cloudflared tunnel login' \
  && res ok "cloudflare-tunnel 不需 root，印出權杖通道與 Access，且不讀出 API 權杖" || res fail "cloudflare-tunnel（rc=$rc）"
out=$(bash "$REPO/install.sh" cloudflare-tunnel --hostname 'bad;host' 2>&1); rc=$?
[ "$rc" != 0 ] && res ok "cloudflare-tunnel 拒絕不合法的主機名稱" || res fail "不合法主機名稱未被拒絕"
out=$(runuser -u mcpdev -- bash "$TMP/install.sh" cloudflare-tunnel --hostname approve.example.com --mark 2>&1); rc=$?
[ "$rc" != 0 ] && [ ! -e /etc/aigate/cloudflare-tunnel.enabled ] && res ok "非 root 不能寫入 Tunnel 標記" || res fail "非 root 寫入標記（rc=$rc）"

# 7. Access 信箱標頭只記入紀錄，不能代替密鑰
reset_log; write_conf "127.0.0.1" "$PORT" ""
python3 -c 'import json
p="/etc/aigate/config.json"; c=json.load(open(p)); c["approval_web"]["trust_access_header"]=True; json.dump(c,open(p,"w"))'
start_gate
st=$(code_of -H 'Cf-Access-Authenticated-User-Email: owner@example.com' "http://127.0.0.1:$PORT/api/pending")
[ "$st" = 401 ] && res ok "只有 Access 信箱標頭、沒有審批密鑰時，不能讀取待審批清單（401）" || res fail "Access 標頭被當成驗證（st=$st）"
mkfile m3.txt
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"/srv/aigate/protected/m3.txt"}' > "$TMP/m3.out" 2>&1 &
AIP=$!
sleep 1
pend=$(curl -s -H "X-Approval-Secret: $SECRET" "http://127.0.0.1:$PORT/api/pending")
RID=$(pfield "$pend" request_id); TOK=$(pfield "$pend" token)
st=$(code_of -X POST -H "X-Approval-Secret: $SECRET" -H 'Cf-Access-Authenticated-User-Email: owner@example.com' -H 'Content-Type: application/json' \
  -d "{\"request_id\":\"$RID\",\"token\":\"$TOK\",\"decision\":\"approve\",\"confirm\":\"m3.txt\"}" "http://127.0.0.1:$PORT/api/decide")
wait "$AIP" || true
if [ "$st" = 200 ] && grep -q '"access_email": "owner@example.com"' "$LOG/log.jsonl" && grep -q '"access_email_verified": false' "$LOG/log.jsonl"; then
  res ok "Access 信箱標頭寫入紀錄，並標明未經閘門驗證"
else
  res fail "Access 信箱未正確記入紀錄（st=$st）"
fi
stop_gate

# 8. doctor：標記 Tunnel 後，審批頁仍只監聽本機
write_conf "127.0.0.1" "$PORT" ""
start_gate
bash "$REPO/install.sh" cloudflare-tunnel --hostname approve.example.com --mark >/dev/null
doc=$(bash "$REPO/install.sh" doctor 2>&1 || true)
printf '%s' "$doc" | grep -q '審批頁仍只綁定本機' && res ok "doctor 在 Tunnel 標記存在時確認審批頁只綁定本機" || res fail "doctor 未確認本機綁定：$(printf '%s' "$doc" | grep -E 'Tunnel|綁定' || true)"
stop_gate
python3 - <<'PY'
import json
p='/etc/aigate/config.json'
d=json.load(open(p))
d.setdefault('approval_web', {})['host']='0.0.0.0'
open(p,'w').write(json.dumps(d))
PY
doc=$(bash "$REPO/install.sh" doctor 2>&1 || true)
printf '%s' "$doc" | grep -q '審批頁必須只監聽 127.0.0.1' && res ok "doctor 在 Tunnel 標記存在且審批頁綁定非本機時判定失敗" || res fail "doctor 未抓到非本機綁定"
rm -f /etc/aigate/cloudflare-tunnel.enabled
# 還原審批頁為只監聽本機，避免留下 host=0.0.0.0 讓後面的測試啟動閘門時被拒絕
write_conf "127.0.0.1" "$PORT" ""
rm -rf "$TMP"
echo "REMOTE APPROVAL SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
