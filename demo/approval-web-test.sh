#!/bin/bash
# 網頁／手機審批、防自批、防偽造、防重放、逾時預設拒絕與推播測試（在 VM 內以 root 執行）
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
TMP=/tmp/web-test
PORT=18787
PUSH_PORT=18788
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

install -d -o root -g root -m 711 "$D"
rm -rf "$TMP" && install -d -o root -g root -m 755 "$TMP"

SECRET="root-super-secret-2026-xyz"
printf '%s\n' "$SECRET" > "$TMP/approval.secret"
chown root:root "$TMP/approval.secret" && chmod 600 "$TMP/approval.secret"

# 模擬推播接收伺服器（驗證推播內容絕不含密鑰或一次性權杖）
cat > "$TMP/push_srv.py" <<'PY'
import http.server, sys
port, outf = int(sys.argv[1]), sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n).decode("utf-8", "replace")
        with open(outf, "a", encoding="utf-8") as f:
            f.write(body + "\n")
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
PY
python3 "$TMP/push_srv.py" "$PUSH_PORT" "$TMP/push.log" &
PUSH_PID=$!
sleep 0.5

cat > "$TMP/web.json" <<JSON
{
  "approval": {
    "timeout_seconds": 3,
    "approver_name": "messiah-web"
  },
  "approval_web": {
    "enabled": true,
    "host": "127.0.0.1",
    "port": $PORT,
    "secret_file": "$TMP/approval.secret"
  },
  "push": {
    "enabled": true,
    "type": "webhook",
    "url": "http://127.0.0.1:$PUSH_PORT/notify",
    "approval_url": "http://127.0.0.1:$PORT/"
  }
}
JSON
chown root:root "$TMP/web.json" && chmod 600 "$TMP/web.json"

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
  rm -f "$SOCK" "$D/web.in"
  mkfifo -m 600 "$D/web.in"
  setsid sh -c "sleep 100000 > $D/web.in" >/dev/null 2>&1 &
  HP=$!
  setsid python3 -u -B /opt/aigate/gate_plus.py "$PROT" "$LOG" "$SOCK" --config "$TMP/web.json" > "$D/web-gate.out" 2>&1 < "$D/web.in" &
  sleep 1.2
}

stop_gate() {
  pkill -f "python3 -u -B /opt/aigate/gate_plus.py" 2>/dev/null || true
  kill "$HP" 2>/dev/null || true
  sleep 0.5
}

echo "===== 網頁／手機審批安全測試 ====="

# 1. aiagent 不可讀審批密鑰與設定檔
if ! runuser -u aiagent -- test -r "$TMP/approval.secret" && ! runuser -u aiagent -- test -r "$TMP/web.json"; then
  res ok "aiagent 無法讀取審批密鑰與設定檔"
else
  res fail "aiagent 無法讀取審批密鑰與設定檔"
fi

reset_log
printf 'web-ok\n' > "$PROT/w1.txt"; chown aigate:aigate "$PROT/w1.txt"
printf 'web-rej\n' > "$PROT/w2.txt"; chown aigate:aigate "$PROT/w2.txt"
printf 'web-to\n' > "$PROT/w3.txt"; chown aigate:aigate "$PROT/w3.txt"
printf 'term-ok\n' > "$PROT/w4.txt"; chown aigate:aigate "$PROT/w4.txt"
start_gate

# 2. 網頁審批頁健康檢查（慢的 VM 上多等一下）
for i in $(seq 1 50); do curl -sf "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break; sleep 0.2; done
curl -sf "http://127.0.0.1:$PORT/health" | grep -q '"ok": true'   && res ok "網頁審批伺服器在 127.0.0.1:$PORT 正常啟動"   || res fail "網頁審批伺服器在 127.0.0.1:$PORT 正常啟動"

# 3. 發起 delete w1.txt：先測 aiagent 自批（無密鑰 401）、錯密鑰（401）、偽造 token（403），再由合法密鑰+一次性 token 一鍵批准，並測重放（409）
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"w1.txt"}' > "$TMP/r1.out" &
AIP=$!
sleep 0.6

# 斷網（egress.sh）啟用時 aiagent 連不到本機埠：此時須確定連線被擋（000），再改由 root 驗證 401
EGRESS=0
if command -v nft >/dev/null 2>&1 && nft list table inet aigate_egress >/dev/null 2>&1; then EGRESS=1; fi
ai_curl() {
  local c
  c=$(runuser -u aiagent -- curl -s -o /dev/null -w '%{http_code}' "$@")
  if [ "$EGRESS" = 1 ] && [ "$c" = 000 ]; then c=$(curl -s -o /dev/null -w '%{http_code}' "$@"); fi
  echo "$c"
}
# 3a. aiagent 嘗試不帶密鑰讀 /api/pending -> 401
st=$(ai_curl "http://127.0.0.1:$PORT/api/pending")
[ "$st" = "401" ] && res ok "aiagent 無密鑰存取 /api/pending 被拒（401）" || res fail "aiagent 無密鑰存取 /api/pending（got $st）"

# 3b. 錯誤密鑰 -> 401
st=$(ai_curl -H "X-Approval-Secret: wrong-secret" "http://127.0.0.1:$PORT/api/pending")
[ "$st" = "401" ] && res ok "錯誤密鑰存取 /api/pending 被拒（401）" || res fail "錯誤密鑰存取 /api/pending（got $st）"

# 3c. 用合法密鑰取得 pending request_id 與一次性 token
pend=$(curl -sf -H "X-Approval-Secret: $SECRET" "http://127.0.0.1:$PORT/api/pending")
REQ_ID=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["pending"][0]["request_id"])' "$pend")
TOKEN=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["pending"][0]["token"])' "$pend")

# 3d. aiagent 嘗試偽造一次性 token + 無密鑰送 /api/decide -> 401
st=$(ai_curl -X POST -H "Content-Type: application/json"   -d "{\"request_id\":\"$REQ_ID\",\"token\":\"forged-token\",\"decision\":\"approve\",\"confirm\":\"w1.txt\"}"   "http://127.0.0.1:$PORT/api/decide")
[ "$st" = "401" ] && res ok "aiagent 嘗試自行批准自己的請求被拒（401）" || res fail "aiagent 自行批准被拒（got $st）"

# 3e. 合法密鑰但偽造 token -> 403
st=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "X-Approval-Secret: $SECRET" -H "Content-Type: application/json"   -d "{\"request_id\":\"$REQ_ID\",\"token\":\"forged-token\",\"decision\":\"approve\",\"confirm\":\"w1.txt\"}"   "http://127.0.0.1:$PORT/api/decide")
[ "$st" = "403" ] && res ok "偽造一次性權杖被拒（403）" || res fail "偽造一次性權杖被拒（got $st）"

# 3f. 合法密鑰 + 正確一次性 token -> 200 一鍵批准
st=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "X-Approval-Secret: $SECRET" -H "Content-Type: application/json"   -d "{\"request_id\":\"$REQ_ID\",\"token\":\"$TOKEN\",\"decision\":\"approve\",\"confirm\":\"w1.txt\"}"   "http://127.0.0.1:$PORT/api/decide")
wait "$AIP"
[ "$st" = "200" ] && grep -q '"ok": true' "$TMP/r1.out" && [ ! -f "$PROT/w1.txt" ]   && res ok "合法密鑰與一次性權杖可由網頁一鍵批准並執行" || res fail "網頁一鍵批准執行失敗（st=$st, out=$(cat "$TMP/r1.out")）"

# 3g. 稽核紀錄必須記載審批管道（web）與審批者（messiah-web）
grep '"event": "approved"' "$LOG/log.jsonl" | grep -q '"channel": "web"'   && grep '"event": "approved"' "$LOG/log.jsonl" | grep -q '"approver": "messiah-web"'   && res ok "稽核紀錄完整記載網頁審批管道與審批者" || res fail "稽核紀錄缺少網頁審批管道或審批者"

# 3h. 重放已使用的 request_id + token -> 409
st=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "X-Approval-Secret: $SECRET" -H "Content-Type: application/json"   -d "{\"request_id\":\"$REQ_ID\",\"token\":\"$TOKEN\",\"decision\":\"approve\",\"confirm\":\"w1.txt\"}"   "http://127.0.0.1:$PORT/api/decide")
[ "$st" = "409" ] && res ok "重放已使用的一次性審批權杖被拒（409）" || res fail "重放審批權杖被拒（got $st）"

# 3i. 驗證推播通知已送出，且絕不包含審批密鑰與一次性權杖
sleep 0.3
if [ -s "$TMP/push.log" ] && ! grep -q "$SECRET" "$TMP/push.log" && ! grep -q "$TOKEN" "$TMP/push.log"; then
  res ok "推播通知已送出且絕未包含審批密鑰或一次性權杖"
else
  res fail "推播通知未送出或意外洩漏密鑰／權杖"
fi

# 4. 網頁一鍵拒絕 w2.txt
runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"w2.txt"}' > "$TMP/r2.out" &
AIP=$!
sleep 0.5
pend=$(curl -sf -H "X-Approval-Secret: $SECRET" "http://127.0.0.1:$PORT/api/pending")
REQ_ID=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["pending"][0]["request_id"])' "$pend")
TOKEN=$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["pending"][0]["token"])' "$pend")
curl -sf -X POST -H "X-Approval-Secret: $SECRET" -H "Content-Type: application/json"   -d "{\"request_id\":\"$REQ_ID\",\"token\":\"$TOKEN\",\"decision\":\"reject\"}"   "http://127.0.0.1:$PORT/api/decide" >/dev/null
wait "$AIP"
grep -q '"ok": false' "$TMP/r2.out" && [ -f "$PROT/w2.txt" ]   && res ok "網頁一鍵拒絕生效，檔案保留" || res fail "網頁一鍵拒絕失敗"

# 5. 審批逾時預設拒絕（timeout_seconds=3）
o=$(runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"w3.txt"}')
echo "$o" | grep -q '審批逾時' && [ -f "$PROT/w3.txt" ] && grep -q '"channel": "timeout"' "$LOG/log.jsonl"   && res ok "審批逾時預設拒絕並記入 timeout 紀錄" || res fail "審批逾時預設拒絕失敗（$o）"

# 6. 終端機審批與網頁審批並行時仍正常運作，並記錄 channel=terminal
B=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/web-gate.out" | wc -l)
(
  for i in $(seq 1 50); do
    n=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/web-gate.out" | wc -l)
    if [ "$n" -gt "$B" ]; then
      code=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/web-gate.out" | tail -1 | cut -d' ' -f2-)
      echo "批准 $code" > "$D/web.in"
      exit 0
    fi
    sleep 0.1
  done
) & TP=$!
o=$(runuser -u aiagent -- python3 "$TMP/ai_send.py" '{"action":"delete","path":"w4.txt"}'); wait "$TP"
echo "$o" | grep -q '"ok": true' && [ ! -f "$PROT/w4.txt" ] && grep '"event": "approved"' "$LOG/log.jsonl" | grep -q '"channel": "terminal"'   && res ok "啟用網頁審批時終端機批准仍正常運作並記錄 channel=terminal" || res fail "終端機批准併用測試失敗（$o）"

stop_gate

# 7. 確認欄逐字比對（回歸：尾端空白曾被網頁去掉）
sed -i 's/"timeout_seconds": 3/"timeout_seconds": 30/' "$TMP/web.json"
for f in "w5.txt" "w5.txt " "w6.txt"; do printf 'x\n' > "$PROT/$f"; chown aigate:aigate "$PROT/$f"; done
start_gate
cat > "$TMP/exact.py" <<'PY'
import json, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
port, secret, tmp, prot = sys.argv[1:5]
base = f"http://127.0.0.1:{port}"
def http(path, data=None, form=False):
    h = {"X-Approval-Secret": secret}
    body = None
    if data is not None:
        body = (urllib.parse.urlencode(data) if form else json.dumps(data)).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=body, headers=h), timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()
def check(n, c): print(("PASS " if c else "FAIL ") + n, flush=True)
def start(name):
    p = subprocess.Popen(["runuser", "-u", "aiagent", "--", "python3", tmp + "/ai_send.py", json.dumps({"action": "delete", "path": name})],
                         stdout=subprocess.PIPE, text=True)
    for _ in range(100):
        items = json.loads(http("/api/pending")[1]).get("pending", [])
        if items: return p, items[0]
        time.sleep(0.1)
    p.kill(); check("取得待審請求 " + repr(name), False); sys.exit(1)
def decide(it, c, form=False):
    return http("/decide" if form else "/api/decide", {"request_id": it["request_id"], "token": it["token"], "decision": "approve", "confirm": c}, form)[0]
import os
p, it = start("w6.txt")
check("一般檔名：網頁確認欄多打尾端空白被拒（400）", decide(it, "w6.txt ") == 400)
check("一般檔名：表單多打開頭空白被拒（400）", decide(it, " w6.txt", True) == 400)
check("一般檔名：逐字相符才批准", decide(it, "w6.txt", True) == 200 and '"ok": true' in p.communicate()[0])
p, it = start("w5.txt ")
want = "w5.txt\\u0020"
check("尾端空白檔名：API 確認字串把空白寫成跳脫碼", it["confirm"] == want and it.get("confirm_escaped") is True)
page = http("/")[1]
check("尾端空白檔名：網頁顯示跳脫碼與提醒", f"<code>{want}</code>" in page and "跳脫碼" in page)
check("尾端空白檔名：終端機提示同一種寫法", f" {want}」" in open("/var/lib/aigate-demo/web-gate.out", encoding="utf-8").read())
check("尾端空白檔名：不帶空白的輸入被拒（400）", decide(it, "w5.txt") == 400 and decide(it, "w5.txt", True) == 400)
check("尾端空白檔名：被拒後檔案仍在", os.path.exists(prot + "/w5.txt "))
check("尾端空白檔名：照跳脫碼輸入才批准，且只刪該檔", decide(it, want, True) == 200 and '"ok": true' in p.communicate()[0]
      and not os.path.exists(prot + "/w5.txt ") and os.path.exists(prot + "/w5.txt"))
import pwd
cyr = "w\u0430.txt"
for name in (cyr, "wa.txt"):
    open(prot + "/" + name, "w").write("x"); u = pwd.getpwnam("aigate"); os.chown(prot + "/" + name, u.pw_uid, u.pw_gid)
p, it = start(cyr)
want = "w\\u0430.txt"
page = http("/")[1]
term = open("/var/lib/aigate-demo/web-gate.out", encoding="utf-8").read()
check("同形字檔名：網頁與終端機都顯示跳脫碼與警示", it["confirm"] == want and "含非 ASCII 字元" in page and "含非 ASCII 字元" in term and f" {want}」" in term)
check("同形字檔名：輸入外觀相同的 ASCII 被拒（400）", decide(it, "wa.txt", True) == 400)
check("同形字檔名：照跳脫碼輸入才批准，且只刪該檔", decide(it, want, True) == 200 and '"ok": true' in p.communicate()[0]
      and not os.path.exists(prot + "/" + cyr) and os.path.exists(prot + "/wa.txt"))
os.remove(prot + "/wa.txt")
PY
python3 "$TMP/exact.py" "$PORT" "$SECRET" "$TMP" "$PROT" > "$TMP/exact.out" 2>&1 || echo "FAIL 確認欄逐字比對測試中斷" >> "$TMP/exact.out"
cat "$TMP/exact.out"
P=$((P + $(grep -c '^PASS ' "$TMP/exact.out")))
F=$((F + $(grep -c '^FAIL ' "$TMP/exact.out")))
rm -f "$PROT/w5.txt" "$PROT/w5.txt " "$PROT/w6.txt"
stop_gate
kill "$PUSH_PID" 2>/dev/null || true
rm -rf "$TMP"
echo "WEB APPROVAL SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
