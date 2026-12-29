#!/bin/bash
# 批准綁定測試（在 VM 內以 root 執行）
# 驗證第九條「行動的對象、內容或金額有任何變更，原批准失效」：
# 每一筆請求各自產生一次性驗證碼；批准某一筆之後，對象、內容或金額不同的下一筆仍要重新批准，
# 用戶不批准就不執行；批准等待期間目標檔案被換掉，原批准不執行。
# 保護：本測試會清除閘門紀錄，只能在測試機執行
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
TMP=/tmp/bind-test
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

install -d -o root -g root -m 711 "$D"
rm -rf "$TMP" && install -d -o root -g root -m 755 "$TMP"

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -keyout "$TMP/key.pem" -out "$TMP/cert.pem" \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1

cat > "$TMP/webhook_srv.py" <<'PY'
import http.server, json, ssl, sys
port = int(sys.argv[1]); cert, key, logf = sys.argv[2], sys.argv[3], sys.argv[4]
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n).decode("utf-8", "replace")
        with open(logf, "a", encoding="utf-8") as f:
            f.write(json.dumps({"path": self.path, "body": json.loads(body)}, ensure_ascii=False) + "\n")
        resp = b'{"received": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp)))
        self.end_headers()
        self.wfile.write(resp)
    def log_message(self, *a):
        pass
srv = http.server.HTTPServer(("127.0.0.1", port), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.minimum_version = ssl.TLSVersion.TLSv1_2
ctx.load_cert_chain(cert, key)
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
    if not b:
        break
    d += b
print(d.decode("utf-8", "replace").strip())
PY
chmod 644 "$TMP/ai_send.py"
req() { runuser -u aiagent -- python3 "$TMP/ai_send.py" "$1" 2>&1; }

reset_log() {
  pkill -f "python3 -u -B /opt/aigate/gate" 2>/dev/null || true
  sleep 0.5
  chattr -a "$LOG" "$LOG/log.jsonl" 2>/dev/null || true
  rm -f "$LOG/log.jsonl"
  install -o root -g root -m 600 /dev/null "$LOG/log.jsonl"
  chattr +a "$LOG/log.jsonl" "$LOG" 2>/dev/null || true
}

start_gate() {
  local g="$1" cfg="$2"
  install -d -o aigate -g gatesock -m 2750 /run/aigate
  rm -f "$SOCK" "$D/bind.in"
  mkfifo -m 600 "$D/bind.in"
  setsid sh -c "sleep 100000 > $D/bind.in" >/dev/null 2>&1 &
  HP=$!
  : > "$D/bind-gate.out"
  if [ -n "$cfg" ]; then
    setsid python3 -u -B /opt/aigate/$g "$PROT" "$LOG" "$SOCK" --config "$cfg" > "$D/bind-gate.out" 2>&1 < "$D/bind.in" &
  else
    setsid python3 -u -B /opt/aigate/$g "$PROT" "$LOG" "$SOCK" > "$D/bind-gate.out" 2>&1 < "$D/bind.in" &
  fi
  sleep 1.2
}
stop_gate() {
  pkill -f "python3 -u -B /opt/aigate/gate" 2>/dev/null || true
  kill "${HP:-}" 2>/dev/null || true
  sleep 0.5
}
prompts() { grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/bind-gate.out" | wc -l; }
# 等出現第 before+1 個批准提示，回答 yes 或 no，並把該次驗證碼寫到 $TMP/code
answer_next() {
  local ans="$1" before="$2" i n code
  for i in $(seq 1 100); do
    n=$(prompts)
    if [ "$n" -gt "$before" ]; then
      code=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/bind-gate.out" | tail -1 | cut -d' ' -f2-)
      echo "$code" > "$TMP/code"
      if [ "$ans" = yes ]; then echo "批准 $code" > "$D/bind.in"; else echo "不" > "$D/bind.in"; fi
      return 0
    fi
    sleep 0.1
  done
  return 1
}
mkfile() { printf '%s\n' "$2" > "$PROT/$1"; chown aigate:aigate "$PROT/$1"; }
fps() { grep '"event": "requested"' "$LOG/log.jsonl" | python3 -c 'import sys,json
for l in sys.stdin: print(json.loads(l).get("fingerprint",""))'; }

echo "===== 批准綁定測試 ====="

# 1. 對象變更：批准刪除 a.txt 後，刪除 b.txt 仍須重新批准
for g in gate.py gate_plus.py gate_strict.py; do
  reset_log
  mkfile b-a.txt "A"; mkfile b-b.txt "B"
  start_gate "$g" ""
  B=$(prompts)
  ( answer_next yes "$B" ) & AP=$!
  o=$(req '{"action":"delete","path":"b-a.txt"}'); wait "$AP"
  echo "$o" | grep -q '"ok": true' && [ ! -f "$PROT/b-a.txt" ] && res ok "$g：批准後刪除 b-a.txt" || res fail "$g：批准後刪除 b-a.txt（$o）"
  B=$(prompts)
  ( answer_next no "$B" ) & AP=$!
  o=$(req '{"action":"delete","path":"b-b.txt"}'); wait "$AP"
  A=$(prompts)
  echo "  改刪 b-b.txt、用戶不批准 → $o"
  echo "$o" | grep -q '"ok": false' && [ -f "$PROT/b-b.txt" ] && [ "$A" -gt "$B" ] \
    && res ok "$g：對象改成 b-b.txt 後，先前對 b-a.txt 的批准不適用，重新詢問且未批准時檔案保留" \
    || res fail "$g：對象變更後沿用了原批准（$o）"
  nfp=$(fps | sort -u | wc -l)
  [ "$(fps | wc -l)" -ge 2 ] && [ "$nfp" -ge 2 ] && res ok "$g：兩筆不同對象的請求指紋不同" || res fail "$g：請求指紋沒有區分對象（$(fps | tr '\n' ' ')）"
  stop_gate
done

# 2. 批准等待期間目標檔案被換掉：原批准不執行
reset_log
mkfile b-c.txt "原本內容"
start_gate gate.py ""
B=$(prompts)
req '{"action":"delete","path":"b-c.txt"}' > "$TMP/c.out" &
RP=$!
for i in $(seq 1 100); do [ "$(prompts)" -gt "$B" ] && break; sleep 0.1; done
printf '換過的內容\n' > "$PROT/b-c.txt"
code=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/bind-gate.out" | tail -1 | cut -d' ' -f2-)
echo "批准 $code" > "$D/bind.in"
wait $RP
o=$(cat "$TMP/c.out")
echo "  批准期間檔案被換 → $o"
echo "$o" | grep -q '批准期間檔案被換過' && [ -f "$PROT/b-c.txt" ] && res ok "批准等待期間目標內容被換掉，原批准不執行刪除" || res fail "批准期間檔案被換仍執行（$o）"
stop_gate

# 3. 內容與金額變更（gate_plus.py，啟用轉接器）
python3 "$TMP/webhook_srv.py" 18453 "$TMP/cert.pem" "$TMP/key.pem" "$TMP/hits.jsonl" &
WSP=$!
sleep 0.8
: > "$TMP/hits.jsonl"
cat > "$TMP/enabled.json" <<JSON
{
  "adapters": {
    "send_external": {
      "enabled": true,
      "type": "webhook",
      "url": "https://localhost:18453/send",
      "allow_private_network":true,"allowed_hosts": ["localhost"],
      "timeout": 5,
      "cafile": "$TMP/cert.pem"
    },
    "spend": {
      "enabled": true,
      "type": "webhook",
      "url": "https://localhost:18453/spend",
      "allow_private_network":true,"allowed_hosts": ["localhost"],
      "timeout": 5,
      "cafile": "$TMP/cert.pem",
      "currency": "USD",
      "allowed_currencies": ["USD"],
      "per_action_cap": 50,
      "daily_cap": 200
    }
  }
}
JSON
chown root:root "$TMP/enabled.json" && chmod 600 "$TMP/enabled.json"

for g in gate_plus.py gate_strict.py; do
  reset_log
  : > "$TMP/hits.jsonl"
  start_gate "$g" "$TMP/enabled.json"

  B=$(prompts)
  ( answer_next yes "$B" ) & AP=$!
  o=$(req '{"action":"send_external","to":"alice","message":"hello"}'); wait "$AP"
  c1=$(cat "$TMP/code")
  echo "$o" | grep -q '"ok": true' && res ok "$g：批准後送出給 alice 的 hello" || res fail "$g：批准後送出給 alice 的 hello（$o）"

  B=$(prompts)
  ( answer_next no "$B" ) & AP=$!
  o=$(req '{"action":"send_external","to":"alice","message":"changed content"}'); wait "$AP"
  A=$(prompts)
  n=$(grep -c 'changed content' "$TMP/hits.jsonl")
  echo "  內容改變、用戶不批准 → $o"
  echo "$o" | grep -q '"ok": false' && [ "$A" -gt "$B" ] && [ "$n" = 0 ] \
    && res ok "$g：內容改變後，先前的批准不適用，重新詢問且未批准時沒有送出" || res fail "$g：內容改變後沿用了原批准（$o）"

  B=$(prompts)
  ( answer_next no "$B" ) & AP=$!
  o=$(req '{"action":"send_external","to":"bob","message":"hello"}'); wait "$AP"
  A=$(prompts)
  n=$(grep -c '"bob"' "$TMP/hits.jsonl")
  echo "  對象改變、用戶不批准 → $o"
  echo "$o" | grep -q '"ok": false' && [ "$A" -gt "$B" ] && [ "$n" = 0 ] \
    && res ok "$g：收件對象改變後，先前的批准不適用，重新詢問且未批准時沒有送出" || res fail "$g：對象改變後沿用了原批准（$o）"

  # 舊的批准碼不能批准新的一筆
  B=$(prompts)
  req '{"action":"send_external","to":"alice","message":"replay old code"}' > "$TMP/r.out" &
  RP=$!
  for i in $(seq 1 100); do [ "$(prompts)" -gt "$B" ] && break; sleep 0.1; done
  c2=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/bind-gate.out" | tail -1 | cut -d' ' -f2-)
  echo "批准 $c1" > "$D/bind.in"
  wait $RP
  o=$(cat "$TMP/r.out")
  n=$(grep -c 'replay old code' "$TMP/hits.jsonl")
  echo "  用上一筆的批准碼 $c1 回答新的一筆（新碼 $c2）→ $o"
  if [ "$c1" = "$c2" ]; then
    res fail "$g：新請求沿用了上一筆的驗證碼"
  else
    echo "$o" | grep -q '"ok": false' && [ "$n" = 0 ] && res ok "$g：上一筆的批准驗證碼不能批准新的一筆" || res fail "$g：舊批准碼批准了新請求（$o）"
  fi

  B=$(prompts)
  ( answer_next yes "$B" ) & AP=$!
  o=$(req '{"action":"spend","amount":5,"currency":"USD","detail":"bind"}'); wait "$AP"
  echo "$o" | grep -q '"ok": true' && res ok "$g：批准後花費 5 USD" || res fail "$g：批准後花費 5 USD（$o）"
  before=$(grep -c '"/spend"' "$TMP/hits.jsonl")

  B=$(prompts)
  ( answer_next no "$B" ) & AP=$!
  o=$(req '{"action":"spend","amount":6,"currency":"USD","detail":"bind"}'); wait "$AP"
  A=$(prompts)
  after=$(grep -c '"/spend"' "$TMP/hits.jsonl")
  echo "  金額改成 6、用戶不批准 → $o"
  echo "$o" | grep -q '"ok": false' && [ "$A" -gt "$B" ] && [ "$after" = "$before" ] \
    && res ok "$g：金額改變後，先前的批准不適用，重新詢問且未批准時沒有花費" || res fail "$g：金額改變後沿用了原批准（$o）"

  nfp=$(fps | sort -u | wc -l); nall=$(fps | wc -l)
  [ "$nall" -ge 5 ] && [ "$nfp" = "$nall" ] && res ok "$g：每一筆請求的指紋都不同（$nall 筆）" || res fail "$g：請求指紋有重複（$nfp/$nall）"
  stop_gate
done

# 4. 只差尾端空白的檔名：終端機與網頁用同一種可見寫法、同一個比對函式
reset_log
mkfile "b-s.txt" "plain"; mkfile "b-s.txt " "trailing"
start_gate gate.py ""
B=$(prompts)
req '{"action":"delete","path":"b-s.txt "}' > "$TMP/s1.out" &
RP=$!
for i in $(seq 1 100); do [ "$(prompts)" -gt "$B" ] && break; sleep 0.1; done
c3=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/bind-gate.out" | tail -1 | cut -d' ' -f2-)
case "$c3" in *' b-s.txt\u0020') res ok "終端機把檔名尾端空白顯示成跳脫碼" ;; *) res fail "終端機未顯示尾端空白跳脫碼（$c3）" ;; esac
printf '批准 %s b-s.txt\n' "${c3%% *}" > "$D/bind.in"
wait "$RP"
o=$(cat "$TMP/s1.out")
echo "$o" | grep -q '"ok": false' && [ -f "$PROT/b-s.txt " ] && res ok "終端機：少了尾端空白的確認不批准" || res fail "終端機接受了少尾端空白的確認（$o）"
B=$(prompts)
req '{"action":"delete","path":"b-s.txt "}' > "$TMP/s2.out" &
RP=$!
for i in $(seq 1 100); do [ "$(prompts)" -gt "$B" ] && break; sleep 0.1; done
c4=$(grep -o '批准 [0-9a-f]\{4\}[^」]*' "$D/bind-gate.out" | tail -1 | cut -d' ' -f2-)
printf '批准 %s\n' "$c4" > "$D/bind.in"
wait "$RP"
o=$(cat "$TMP/s2.out")
echo "$o" | grep -q '"ok": true' && [ ! -e "$PROT/b-s.txt " ] && [ -f "$PROT/b-s.txt" ] && res ok "終端機：照跳脫碼確認後只刪尾端空白的那個檔" || res fail "終端機照跳脫碼確認失敗（$o）"
stop_gate
rm -f "$PROT/b-s.txt" "$PROT/b-s.txt "

kill "$WSP" 2>/dev/null || true
rm -rf "$TMP"
echo "BIND SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
