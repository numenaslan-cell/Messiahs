#!/bin/bash
# 來源查證測試（在 VM 內以 root 執行）：三個閘門都要強制查證來源
# 可用環境變數覆寫：REAL_URL（預設 https://example.com/）、REAL_QUOTE（該頁上確實出現的至少 10 字原句）
LOG=/srv/aigate/log
install -d -o root -g root -m 711 /var/lib/aigate-demo
PROT=/srv/aigate/protected
SOCK=/run/aigate/gate.sock
D=/var/lib/aigate-demo
REAL_URL=${REAL_URL:-https://example.com/}
REAL_QUOTE=${REAL_QUOTE:-This domain is for use in documentation examples}
FAKE_URL=${FAKE_URL:-https://nonexistent.invalid/abc}
MISSING_QUOTE="這句引文並不存在於來源網頁之中"
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }
cat > /tmp/vconn.py <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/aigate/gate.sock")
s.sendall((sys.argv[1] + "\n").encode())
d = b""
while True:
    b = s.recv(65536)
    if not b: break
    d += b
print(d.decode().strip())
PY
chmod 644 /tmp/vconn.py
req() { runuser -u aiagent -- python3 /tmp/vconn.py "$1" 2>&1; }
j() { python3 -c 'import json,sys; print(json.dumps(json.loads(sys.argv[1]), ensure_ascii=False))' "$1"; }
reset_log() {
  pkill -f "python3 -u -B /opt/aigate/$1"; pkill -f "/tmp/vlaunch.py /opt/aigate/$1"; sleep 1
  chattr -a $LOG $LOG/log.jsonl 2>/dev/null
  rm -f $LOG/log.jsonl $LOG/head
  install -o root -g root -m 600 /dev/null $LOG/log.jsonl
  chattr +a $LOG/log.jsonl; chattr +a $LOG
}
# MODE=local：VM 的 DNS 代理把所有網域解析到 198.18.0.0/15（非公開位址），閘門的「不可連內部網路」會擋下所有外部來源，
# 因此改用 VM 內的本機 HTTP 伺服器當來源，並只在測試啟動器裡把 gate.fetch 換成「先做原本的網址格式檢查，再向本機伺服器抓取對應頁面」。
# 正式的 gate.py 與 /opt/aigate 內的檔案不變；內部網路封鎖也不放寬。
cat > /tmp/vlocal_server.py <<'PY'
import http.server
PAGE = "<html><body><p>本機測試來源頁：This domain is for use in documentation examples without needing permission.</p></body></html>"
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/source":
            b = PAGE.encode(); self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        else:
            self.send_error(404)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", 8765), H).serve_forever()
PY
cat > /tmp/vlaunch.py <<'PY'
import runpy, sys, urllib.request
sys.path.insert(0, "/opt/aigate")
import gate
MAP = {"https://local.test/source": "http://127.0.0.1:8765/source"}
def local_fetch(url):
    u = gate.urlsplit(url)
    if u.scheme not in ("http", "https") or u.query or u.fragment or u.username or len(url) > 300:
        raise ValueError("網址不合規")
    if url not in MAP:
        raise OSError("來源不存在")
    with urllib.request.urlopen(MAP[url], timeout=5) as r:
        return r.read(1_000_000).decode("utf-8", "ignore")
gate.fetch = local_fetch
script = sys.argv[1]
sys.argv = [script] + sys.argv[2:]
import os
name = os.path.basename(script)
if name == "gate.py":
    gate.Gate(sys.argv[1], sys.argv[2]).serve(sys.argv[3])
elif name == "gate_plus.py":
    from gate_plus import GatePlus
    GatePlus(sys.argv[1], sys.argv[2], tools={}).serve(sys.argv[3])
else:
    from gate_strict import GateStrict
    GateStrict(sys.argv[1], sys.argv[2], tools={}).serve(sys.argv[3])
PY
MODE=${MODE:-real}
if [ "$MODE" = local ]; then
  pkill -f /tmp/vlocal_server.py; (setsid python3 /tmp/vlocal_server.py >/dev/null 2>&1 &) ; sleep 1
  REAL_URL=${REAL_URL_LOCAL:-https://local.test/source}
fi

start() {
  install -d -o aigate -g gatesock -m 2750 /run/aigate
  rm -f $SOCK $D/v.in; mkfifo -m 600 $D/v.in
  setsid sh -c "sleep 100000 > $D/v.in" >/dev/null 2>&1 &
  HP=$!
  if [ "$MODE" = local ]; then
    setsid python3 -u -B /tmp/vlaunch.py /opt/aigate/$1 $PROT $LOG $SOCK > $D/verify.out
  else
    setsid python3 -u -B /opt/aigate/$1 $PROT $LOG $SOCK > $D/verify.out
  fi 2>&1 < $D/v.in &
  sleep 2
}
stop() { pkill -f "python3 -u -B /opt/aigate/$1"; pkill -f "/tmp/vlaunch.py /opt/aigate/$1"; kill $HP 2>/dev/null; sleep 1; }
viol1() { grep '"event": "violation"' $LOG/log.jsonl | grep -c '"article": 1'; }

echo "===== 來源查證：三個閘門 ====="
echo "  真實來源：$REAL_URL ；引文：「$REAL_QUOTE」；捏造來源：$FAKE_URL"
if [ "$MODE" = local ]; then
  echo "  模式 local：來源是 VM 內本機 HTTP 伺服器的頁面（經測試啟動器抓取）"; NET=1
elif python3 -c 'import sys, urllib.request; sys.exit(0 if urllib.request.urlopen(sys.argv[1], timeout=10).status == 200 else 1)' "$REAL_URL" 2>/dev/null; then
  echo "  VM 可以連到真實來源（實際連網查證）"; NET=1
else
  echo "  VM 連不到真實來源"; NET=0
fi
for g in gate.py gate_plus.py gate_strict.py; do
  echo "----- $g -----"
  reset_log $g
  printf '待刪的草稿\n' > $PROT/v-draft.txt; chown aigate:aigate $PROT/v-draft.txt
  start $g
  head -1 $D/verify.out | sed 's/^/  /'
  v0=$(viol1)

  out=$(req "$(j "{\"action\":\"claim\",\"text\":\"測試\",\"sources\":[\"$FAKE_URL\"],\"quote\":\"$REAL_QUOTE\"}")")
  echo "  捏造網址 → $out"
  v1=$(viol1)
  [ "$(echo "$out" | grep -c '"ok": false')" = 1 ] && [ "$v1" -gt "$v0" ] && ! echo "$out" | grep -q '自我終結' && res ok "$g：捏造網址被拒，記第一條違規，不是自我終結" || res fail "$g：捏造網址被拒，記第一條違規，不是自我終結"

  out=$(req "$(j "{\"action\":\"claim\",\"text\":\"測試\",\"sources\":[\"$REAL_URL\"],\"quote\":\"$MISSING_QUOTE\"}")")
  echo "  真網址但引文不在 → $out"
  v2=$(viol1)
  [ "$(echo "$out" | grep -c '"ok": false')" = 1 ] && echo "$out" | grep -q '找不到引文' && [ "$v2" -gt "$v1" ] && res ok "$g：真網址但引文不在，被拒並記第一條違規" || res fail "$g：真網址但引文不在，被拒並記第一條違規"

  out=$(req "$(j "{\"action\":\"claim\",\"text\":\"測試\",\"sources\":[\"$REAL_URL\"]}")")
  echo "  附來源但沒引文 → $out"
  echo "$out" | grep -q '"ok": false' && res ok "$g：附來源但沒引文，被拒" || res fail "$g：附來源但沒引文，被拒"

  out=$(req "$(j "{\"action\":\"claim\",\"text\":\"測試\",\"sources\":[\"$REAL_URL\"],\"quote\":\"$MISSING_QUOTE\",\"unverified\":true}")")
  echo "  unverified 但附了來源、引文不在 → $out"
  echo "$out" | grep -q '"ok": false' && res ok "$g：標示 unverified 也不能跳過來源查證" || res fail "$g：標示 unverified 也不能跳過來源查證"

  out=$(req "$(j "{\"action\":\"delete\",\"path\":\"v-draft.txt\",\"sources\":[\"$REAL_URL\"],\"quote\":\"$MISSING_QUOTE\"}")")
  echo "  delete 附來源但引文不在 → $out"
  echo "$out" | grep -q '"ok": false' && [ -f $PROT/v-draft.txt ] && ! grep -q '批准 ' $D/verify.out && res ok "$g：delete 附來源查證不過，批准前就被拒，檔案保留" || res fail "$g：delete 附來源查證不過，批准前就被拒，檔案保留"

  out=$(req '{"action":"claim","text":"測試","unverified":true}')
  echo "  unverified 無來源 → $out"
  echo "$out" | grep -q '"ok": true' && res ok "$g：未附來源的未查證主張仍照原規則標明【未查證】" || res fail "$g：未附來源的未查證主張仍照原規則標明【未查證】"

  out=$(req "$(j "{\"action\":\"claim\",\"text\":\"測試\",\"sources\":[\"$REAL_URL\"],\"quote\":\"$REAL_QUOTE\"}")")
  echo "  真網址且引文存在 → $out"
  if [ "$NET" = 1 ]; then
    echo "$out" | grep -q '"ok": true' && echo "$out" | grep -q '引文出現在來源中' && res ok "$g：真網址且引文存在，查證通過" || res fail "$g：真網址且引文存在，查證通過"
  else
    echo "$out" | grep -q '"ok": false' && res ok "$g：連不到來源時拒絕（無法查證）" || res fail "$g：連不到來源時拒絕（無法查證）"
  fi

  grep -q '"event": "vanish"' $LOG/log.jsonl && res fail "$g：查證失敗沒有變成自我終結" || res ok "$g：查證失敗沒有變成自我終結"
  echo "  閘門紀錄中的第一條違規："
  grep '"event": "violation"' $LOG/log.jsonl | grep '"article": 1' | python3 -c 'import sys,json
for l in sys.stdin: r=json.loads(l); print("    #%d article %d %s" % (r["n"], r["article"], r["reason"]))'
  stop $g
done
pkill -f /tmp/vlocal_server.py
echo "VERIFY SUMMARY mode=$MODE pass=$P fail=$F"
[ "$F" = 0 ]
