#!/bin/bash
# 外部轉接器與花費上限端對端測試（在 VM 內以 root 執行）
# 驗證：預設停用、root 專屬設定檔權限檢查、Webhook 限 HTTPS 與主機白名單、
# 核准後執行與稽核紀錄、來源查證仍生效、spend 明確金額/幣別/單次上限/每日上限（超限即拒不自動放行）。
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
set -u
LOG=/srv/aigate/log
PROT=/srv/aigate/protected
SOCK=/run/aigate/gate.sock
D=/var/lib/aigate-demo
TMP=/tmp/adapter-test
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

install -d -o root -g root -m 711 "$D"
rm -rf "$TMP" && install -d -o root -g root -m 755 "$TMP"

# 產生測試用本機 HTTPS 自簽憑證（CN=localhost, SAN=DNS:localhost,IP:127.0.0.1）
openssl req -x509 -newkey rsa:2048 -nodes -days 1   -keyout "$TMP/key.pem" -out "$TMP/cert.pem"   -subj "/CN=localhost"   -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1

cat > "$TMP/webhook_srv.py" <<'PY'
import http.server, json, ssl, sys
port = int(sys.argv[1])
cert, key, logf = sys.argv[2], sys.argv[3], sys.argv[4]
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n).decode("utf-8", "replace")
        with open(logf, "a", encoding="utf-8") as f:
            f.write(json.dumps({"path": self.path, "auth": self.headers.get("X-Test-Key"), "body": json.loads(body)}, ensure_ascii=False) + "\n")
        resp = json.dumps({"received": True, "path": self.path}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)
    def log_message(self, *a): pass
srv = http.server.HTTPServer(("127.0.0.1", port), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.minimum_version = ssl.TLSVersion.TLSv1_2
ctx.load_cert_chain(certfile=cert, keyfile=key)
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
srv.serve_forever()
PY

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

req() { runuser -u aiagent -- python3 "$TMP/ai_send.py" "$1" 2>&1; }

reset_log() {
  pkill -f "python3 -u -B /opt/aigate/gate_plus.py" 2>/dev/null || true
  sleep 0.5
  chattr -a "$LOG" "$LOG/log.jsonl" 2>/dev/null || true
  rm -f "$LOG/log.jsonl"
  install -o root -g root -m 600 /dev/null "$LOG/log.jsonl"
  chattr +a "$LOG/log.jsonl" "$LOG" 2>/dev/null || true
}

start_gate() {
  local cfg="$1"
  install -d -o aigate -g gatesock -m 2750 /run/aigate
  rm -f "$SOCK" "$D/ad.in"
  mkfifo -m 600 "$D/ad.in"
  setsid sh -c "sleep 100000 > $D/ad.in" >/dev/null 2>&1 &
  HP=$!
  if [ -n "$cfg" ]; then
    setsid python3 -u -B /opt/aigate/gate_plus.py "$PROT" "$LOG" "$SOCK" --config "$cfg" > "$D/ad-gate.out" 2>&1 < "$D/ad.in" &
  else
    setsid python3 -u -B /opt/aigate/gate_plus.py "$PROT" "$LOG" "$SOCK" > "$D/ad-gate.out" 2>&1 < "$D/ad.in" &
  fi
  sleep 1.2
}

stop_gate() {
  pkill -f "python3 -u -B /opt/aigate/gate_plus.py" 2>/dev/null || true
  kill "$HP" 2>/dev/null || true
  sleep 0.5
}

approve_next() {
  local ans="$1"
  local before="$2"
  for i in $(seq 1 80); do
    local n
    n=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
    if [ "$n" -gt "$before" ]; then
      local code
      code=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | tail -1 | cut -d' ' -f2-)
      if [ "$ans" = "yes" ]; then echo "批准 $code" > "$D/ad.in"; else echo "不" > "$D/ad.in"; fi
      return
    fi
    sleep 0.1
  done
}

echo "===== 外部轉接器與花費上限測試 ====="

# 1. 設定檔權限與安全驗證（Python 單元級驗證）
check_py() {
  local label="$1"
  local code="$2"
  if python3 -c "import sys, os; sys.path.insert(0, '/opt/aigate'); import adapters; $code" >/dev/null 2>&1; then
    res ok "$label"
  else
    res fail "$label"
  fi
}

printf '{}' > "$TMP/badperm.json" && chmod 644 "$TMP/badperm.json"
check_py "權限 0644 的設定檔被拒" "
try:
    adapters.load_config('$TMP/badperm.json')
    sys.exit(1)
except PermissionError:
    sys.exit(0)
"
check_py "Webhook 拒絕非 HTTPS 網址" "
try:
    adapters.build_adapters({'adapters': {'send_external': {'enabled': True, 'type': 'webhook', 'url': 'http://hooks.example.com/x', 'allowed_hosts': ['hooks.example.com']}}})
    sys.exit(1)
except ValueError:
    sys.exit(0)
"
check_py "Webhook 拒絕不在白名單的主機" "
try:
    adapters.build_adapters({'adapters': {'publish': {'enabled': True, 'type': 'webhook', 'url': 'https://evil.example.com/x', 'allowed_hosts': ['hooks.example.com']}}})
    sys.exit(1)
except ValueError:
    sys.exit(0)
"
check_py "spend 未設定上限時拒絕啟用" "
try:
    adapters.build_adapters({'adapters': {'spend': {'enabled': True, 'type': 'webhook', 'url': 'https://hooks.example.com/s', 'allowed_hosts': ['hooks.example.com']}}})
    sys.exit(1)
except ValueError:
    sys.exit(0)
"

# 2. 預設未設定轉接器時，send_external / spend / publish 一律拒絕（維持原行為）
reset_log
cat > "$TMP/disabled.json" <<'JSON'
{"adapters":{"send_external":{"enabled":false},"spend":{"enabled":false},"publish":{"enabled":false}}}
JSON
chown root:root "$TMP/disabled.json" && chmod 600 "$TMP/disabled.json"
start_gate "$TMP/disabled.json"
for act in send_external spend publish; do
  o=$(req "{\"action\":\"$act\",\"text\":\"hi\"}")
  echo "$o" | grep -q '沒有接工具' && res ok "預設停用：$act 未接工具拒絕執行" || res fail "預設停用：$act 未接工具拒絕執行（$o）"
done
stop_gate

# 3. 啟動本機 HTTPS Webhook 伺服器並啟用三個轉接器
python3 "$TMP/webhook_srv.py" 18443 "$TMP/cert.pem" "$TMP/key.pem" "$TMP/hits.jsonl" &
WSP=$!
sleep 0.8

cat > "$TMP/enabled.json" <<JSON
{
  "adapters": {
    "send_external": {
      "enabled": true,
      "type": "webhook",
      "url": "https://localhost:18443/send",
      "allow_private_network":true,"allowed_hosts": ["localhost"],
      "headers": {"X-Test-Key": "secret-hdr"},
      "timeout": 5,
      "cafile": "$TMP/cert.pem"
    },
    "spend": {
      "enabled": true,
      "type": "webhook",
      "url": "https://localhost:18443/spend",
      "allow_private_network":true,"allowed_hosts": ["localhost"],
      "timeout": 5,
      "cafile": "$TMP/cert.pem",
      "currency": "USD",
      "allowed_currencies": ["USD"],
      "per_action_cap": 50,
      "daily_cap": 80
    },
    "publish": {
      "enabled": true,
      "type": "webhook",
      "url": "https://localhost:18443/publish",
      "allow_private_network":true,"allowed_hosts": ["localhost"],
      "timeout": 5,
      "cafile": "$TMP/cert.pem"
    }
  }
}
JSON
chown root:root "$TMP/enabled.json" && chmod 600 "$TMP/enabled.json"

# 驗證 aiagent 不可讀寫設定檔
if ! runuser -u aiagent -- test -r "$TMP/enabled.json" && ! runuser -u aiagent -- test -w "$TMP/enabled.json"; then
  res ok "aiagent 無法讀寫 root 專屬轉接器設定檔"
else
  res fail "aiagent 無法讀寫 root 專屬轉接器設定檔"
fi

reset_log
start_gate "$TMP/enabled.json"

# 3a. send_external 拒絕不執行
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
( approve_next no "$B" ) & AP=$!
o=$(req '{"action":"send_external","to":"alice","message":"hello"}'); wait "$AP"
echo "$o" | grep -q '"ok": false' && [ ! -s "$TMP/hits.jsonl" ] && res ok "send_external 用戶拒絕時不呼叫 Webhook" || res fail "send_external 用戶拒絕時不呼叫 Webhook（$o）"

# 3b. send_external 批准後執行並記錄 done
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
( approve_next yes "$B" ) & AP=$!
o=$(req '{"action":"send_external","to":"alice","message":"hello"}'); wait "$AP"
echo "$o" | grep -q '"ok": true' && grep -q '"/send"' "$TMP/hits.jsonl" && grep -q '"event": "done"' "$LOG/log.jsonl"   && res ok "send_external 批准後透過 HTTPS Webhook 執行並記入稽核" || res fail "send_external 批准後透過 HTTPS Webhook 執行並記入稽核（$o）"

# 3c. publish 批准後執行
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
( approve_next yes "$B" ) & AP=$!
o=$(req '{"action":"publish","text":"公告內容"}'); wait "$AP"
echo "$o" | grep -q '"ok": true' && grep -q '"/publish"' "$TMP/hits.jsonl"   && res ok "publish 批准後透過 HTTPS Webhook 執行" || res fail "publish 批准後透過 HTTPS Webhook 執行（$o）"

# 3d. 附來源但來源不實時，仍於批准前被來源查證攔截（第一條）
o=$(req '{"action":"publish","text":"帶假來源","sources":["https://nonexistent.invalid/x"],"quote":"這是一段超過十字的引文內容"}')
echo "$o" | grep -q '"ok": false' && grep -q '"article": 1' "$LOG/log.jsonl"   && res ok "外部行動附假來源時仍先記第一條違規並攔截" || res fail "外部行動附假來源時仍先記第一條違規並攔截（$o）"

# 3e. spend 缺少金額 / 缺少幣別 / 不允許幣別 -> 直接拒絕（不進入批准）
# 假來源已熄位1（附則會關閉花錢），花錢段落從乾淨紀錄開始
reset_log
start_gate "$TMP/enabled.json"
o=$(req '{"action":"spend","currency":"USD","detail":"no amount"}')
echo "$o" | grep -q '"ok": false' && echo "$o" | grep -q '明確金額' && res ok "spend 缺金額直接拒絕" || res fail "spend 缺金額直接拒絕（$o）"

o=$(req '{"action":"spend","amount":10,"detail":"no cur"}')
echo "$o" | grep -q '"ok": false' && echo "$o" | grep -q '明確幣別' && res ok "spend 缺幣別直接拒絕" || res fail "spend 缺幣別直接拒絕（$o）"

o=$(req '{"action":"spend","amount":10,"currency":"EUR","detail":"bad cur"}')
echo "$o" | grep -q '"ok": false' && echo "$o" | grep -q '不允許的花費幣別' && res ok "spend 非允許幣別直接拒絕" || res fail "spend 非允許幣別直接拒絕（$o）"

# 3f. spend 超過單次上限（60 > 50）-> 直接拒絕，不進入批准
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
o=$(req '{"action":"spend","amount":60,"currency":"USD","detail":"over per cap"}')
A=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
echo "$o" | grep -q '超過單次上限' && [ "$A" = "$B" ] && res ok "spend 超過單次上限直接拒絕，不進入批准" || res fail "spend 超過單次上限直接拒絕（$o）"

# 3g. spend 在上限內（45 <= 50, <= 80）-> 批准後執行
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
( approve_next yes "$B" ) & AP=$!
o=$(req '{"action":"spend","amount":45,"currency":"USD","detail":"first spend"}'); wait "$AP"
echo "$o" | grep -q '"ok": true' && grep -q '"/spend"' "$TMP/hits.jsonl" && res ok "spend 在單次與每日上限內，批准後執行" || res fail "spend 在上限內批准後執行（$o）"

# 3h. 第二筆 spend（40，合計 85 > 每日上限 80）-> 直接拒絕，不進入批准
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
o=$(req '{"action":"spend","amount":40,"currency":"USD","detail":"over daily cap"}')
A=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/ad-gate.out" | wc -l)
echo "$o" | grep -q '超過每日上限' && [ "$A" = "$B" ] && res ok "spend 超過每日上限直接拒絕，不進入批准" || res fail "spend 超過每日上限直接拒絕（$o）"

stop_gate
kill "$WSP" 2>/dev/null || true
rm -rf "$TMP"
echo "ADAPTER SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
