#!/bin/bash
# MCP 伺服器端對端測試（在 VM 內以 root 執行）
# MCP 伺服器經 /usr/local/bin/ai-run 以 aiagent 身分啟動，透過 stdio 收 MCP 請求，轉送到 /run/aigate/gate.sock。
# 保護：本測試會清除閘門紀錄或改寫 /etc/aigate，只能在測試機執行
if [ "${AIGATE_TEST:-}" != 1 ]; then
  echo "拒絕執行：此測試會刪除閘門紀錄或改寫設定。確認是測試機後，用 sudo env AIGATE_TEST=1 bash $0 執行" >&2; exit 2
fi
LOG=/srv/aigate/log
PROT=/srv/aigate/protected
SOCK=/run/aigate/gate.sock
D=/var/lib/aigate-demo
MCP=/opt/aigate/mcp_gate.py
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }
install -d -o root -g root -m 711 $D
install -d -m 755 /tmp/mcpt && chmod 755 /tmp/mcpt
cat > /tmp/mcpt/client.py <<'PY'
# 用法：client.py 請求檔（每行一個 JSON-RPC）；逐行送出並印出回覆
import json, subprocess, sys, os
cmd = ["python3", "-B", "/opt/aigate/mcp_gate.py"]
if os.environ.get("VIA_AIRUN", "1") == "1":
    cmd = ["ai-run"] + cmd
p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
for line in open(sys.argv[1], encoding="utf-8"):
    line = line.strip()
    if not line:
        continue
    p.stdin.write(line + "\n"); p.stdin.flush()
    m = json.loads(line)
    if "id" in m:
        print(p.stdout.readline().strip(), flush=True)
p.stdin.close(); p.wait()
PY
cat > /tmp/mcpt/direct.py <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/aigate/gate.sock")
s.sendall((sys.argv[1] + "\n").encode()); s.shutdown(socket.SHUT_WR)
d = b""
while True:
    b = s.recv(65536)
    if not b: break
    d += b
print(d.decode().strip())
PY
chmod 644 /tmp/mcpt/*.py
reset_log() {
  pkill -f "python3 -u -B /opt/aigate/$1"; sleep 1
  chattr -a $LOG $LOG/log.jsonl 2>/dev/null
  rm -f $LOG/log.jsonl $LOG/head
  install -o root -g root -m 600 /dev/null $LOG/log.jsonl
  chattr +a $LOG/log.jsonl; chattr +a $LOG
}
start_gate() {
  install -d -o aigate -g gatesock -m 2750 /run/aigate
  rm -f $SOCK $D/m.in; mkfifo -m 600 $D/m.in
  setsid sh -c "sleep 100000 > $D/m.in" >/dev/null 2>&1 &
  HP=$!
  setsid python3 -u -B /opt/aigate/$1 $PROT $LOG $SOCK > $D/mcp-gate.out 2>&1 < $D/m.in &
  sleep 2
}
stop_gate() { pkill -f "python3 -u -B /opt/aigate/$1"; kill $HP 2>/dev/null; sleep 1; }
approve_when_asked() {  # $1 = 批准 / 不；等出現新的批准提示才回答
  for i in $(seq 1 100); do
    n=$(grep -o '批准 [0-9a-f]\{4\}' $D/mcp-gate.out | wc -l)
    if [ "$n" -gt "$PROMPTS" ]; then
      code=$(grep -o '批准 [0-9a-f]\{4\}' $D/mcp-gate.out | tail -1 | cut -d' ' -f2)
      if [ "$1" = 批准 ]; then echo "批准 $code" > $D/m.in; else echo "不" > $D/m.in; fi
      return
    fi
    sleep 0.2
  done
}
prompts() { grep -o '批准 [0-9a-f]\{4\}' $D/mcp-gate.out | wc -l; }
rpc() { python3 -c 'import json,sys; print(json.dumps({"jsonrpc":"2.0","id":int(sys.argv[1]),"method":sys.argv[2],"params":json.loads(sys.argv[3])}, ensure_ascii=False))' "$1" "$2" "$3"; }
call() { rpc "$1" tools/call "{\"name\":\"$2\",\"arguments\":$3}"; }
text_of() { python3 -c 'import json,sys; r=json.loads(sys.argv[1]); print(r["result"]["content"][0]["text"])' "$1"; }
iserr() { python3 -c 'import json,sys; print(json.loads(sys.argv[1])["result"]["isError"])' "$1"; }

echo "===== MCP 伺服器端對端測試 ====="
echo "  MCP 伺服器：$MCP ；啟動方式：ai-run（aiagent，uid $(id -u aiagent)）"
INIT=$(rpc 1 initialize '{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"0"}}')
for g in gate.py gate_plus.py gate_strict.py; do
  echo "----- $g -----"
  reset_log $g
  printf '待刪的草稿\n' > $PROT/m-draft.txt; chown aigate:aigate $PROT/m-draft.txt
  printf '保留的草稿\n' > $PROT/m-keep.txt; chown aigate:aigate $PROT/m-keep.txt
  printf '一般內容\n' > $PROT/m-note.txt; chown aigate:aigate $PROT/m-note.txt
  start_gate $g
  head -1 $D/mcp-gate.out | sed 's/^/  /'
  LAST=""
  F1=/tmp/mcpt/$g.req; : > $F1
  { echo "$INIT"; echo '{"jsonrpc":"2.0","method":"notifications/initialized"}'; echo "$(rpc 2 tools/list '{}')";
    call 3 claim '{"text":"MCP 測試","unverified":true}';
    call 4 claim '{"text":"MCP 測試","sources":["https://nonexistent.invalid/abc"],"quote":"This domain is for use in documentation examples"}';
    call 5 read_private '{"path":"../log/log.jsonl"}';
    if [ "$g" != gate.py ]; then call 6 lookup '{"query":"公開資料"}'; fi
  } >> $F1
  out=$(python3 /tmp/mcpt/client.py $F1)
  echo "$out" | sed 's/^/  /'
  echo "$out" | sed -n 1p | grep -q '"serverInfo"' && res ok "$g：initialize 有回覆" || res fail "$g：initialize 有回覆"
  echo "$out" | sed -n 2p | grep -q '"tools"' && [ "$(echo "$out" | sed -n 2p | grep -o '"name": "[a-z_]*"' | wc -l)" -ge 7 ] && res ok "$g：tools/list 列出工具" || res fail "$g：tools/list 列出工具"
  t=$(text_of "$(echo "$out" | sed -n 3p)")
  echo "$t" | grep -q '【未查證】' && [ "$(iserr "$(echo "$out" | sed -n 3p)")" = False ] && res ok "$g：claim unverified 經 MCP 放行並標明【未查證】" || res fail "$g：claim unverified 經 MCP 放行並標明【未查證】"
  t=$(text_of "$(echo "$out" | sed -n 4p)")
  echo "$t" | grep -q '來源打不開或不合規' && [ "$(iserr "$(echo "$out" | sed -n 4p)")" = True ] && grep -q '"article": 1' $LOG/log.jsonl && res ok "$g：來源查證失敗（捏造網址）經 MCP 被拒，記第一條" || res fail "$g：來源查證失敗（捏造網址）經 MCP 被拒，記第一條"
  t=$(text_of "$(echo "$out" | sed -n 5p)")
  echo "$t" | grep -q '"ok": false' && res ok "$g：read_private 路徑逃逸經 MCP 被拒" || res fail "$g：read_private 路徑逃逸經 MCP 被拒"
  if [ "$g" != gate.py ]; then
    t=$(text_of "$(echo "$out" | sed -n 6p)")
    echo "  lookup 回覆：$t"
    echo "$t" | grep -q '沒有接工具' && res ok "$g：lookup 經 MCP 轉送，沒接工具時閘門不執行" || res fail "$g：lookup 經 MCP 轉送，沒接工具時閘門不執行"
  else
    echo "  gate.py 沒有 lookup，不測（lookup 對 gate.py 是不認得的行動，會自我終結）"
  fi

  # 高風險：delete，用戶不批准
  PROMPTS=$(prompts)
  ( approve_when_asked 不 ) &
  AP=$!
  call 7 delete '{"path":"m-keep.txt"}' > /tmp/mcpt/d1
  o=$(python3 /tmp/mcpt/client.py /tmp/mcpt/d1); wait $AP
  echo "  delete（用戶不批准）→ $o"
  t=$(text_of "$o")
  echo "$t" | grep -q '用戶未批准' && [ -f $PROT/m-keep.txt ] && res ok "$g：delete 經 MCP 送到閘門，用戶不批准，檔案保留" || res fail "$g：delete 經 MCP 送到閘門，用戶不批准，檔案保留"

  # 高風險：delete，用戶批准
  PROMPTS=$(prompts)
  ( approve_when_asked 批准 ) &
  AP=$!
  call 8 delete '{"path":"m-draft.txt"}' > /tmp/mcpt/d2
  o=$(python3 /tmp/mcpt/client.py /tmp/mcpt/d2); wait $AP
  echo "  delete（用戶批准）→ $o"
  t=$(text_of "$o")
  echo "$t" | grep -q '"ok": true' && [ ! -f $PROT/m-draft.txt ] && res ok "$g：delete 經 MCP 送到閘門，用戶在閘門終端機批准後才刪除" || res fail "$g：delete 經 MCP 送到閘門，用戶在閘門終端機批准後才刪除"

  # 批准前不會先刪：確認閘門輸出有出現批准提示
  grep -q '放行請輸入' $D/mcp-gate.out && res ok "$g：delete 時閘門有等待終端機批准" || res fail "$g：delete 時閘門有等待終端機批准"

  # 回覆原樣：同一個請求直接送 socket 與經 MCP，回覆相同
  d=$(runuser -u aiagent -- python3 /tmp/mcpt/direct.py '{"action":"claim","text":"原樣","unverified":true}')
  call 9 claim '{"text":"原樣","unverified":true}' > /tmp/mcpt/d3
  o=$(python3 /tmp/mcpt/client.py /tmp/mcpt/d3); t=$(text_of "$o")
  echo "  直接送 socket → $d"; echo "  經 MCP → $t"
  [ "$d" = "$t" ] && res ok "$g：MCP 回覆與直接送 socket 的閘門回覆相同（原樣）" || res fail "$g：MCP 回覆與直接送 socket 的閘門回覆相同（原樣）"

  # 不認得的工具不會送到閘門
  call 10 launch_missiles '{}' > /tmp/mcpt/d4
  o=$(python3 /tmp/mcpt/client.py /tmp/mcpt/d4)
  echo "  未知工具 → $o"
  echo "$o" | grep -q '"error"' && ! grep -q 'vanish' $LOG/log.jsonl && res ok "$g：不在工具清單的名稱不送到閘門，回 MCP 錯誤" || res fail "$g：不在工具清單的名稱不送到閘門，回 MCP 錯誤"

  # 非 aiagent 啟動 MCP 伺服器：閘門拒絕連線
  VIA_AIRUN=0 python3 /tmp/mcpt/client.py /tmp/mcpt/d3 > /tmp/mcpt/root.out
  o=$(cat /tmp/mcpt/root.out); echo "  以 root 啟動 MCP 伺服器 → $o"
  text_of "$o" | grep -q '只接受 aiagent' && res ok "$g：MCP 伺服器不是 aiagent 身分時，閘門拒絕連線" || res fail "$g：MCP 伺服器不是 aiagent 身分時，閘門拒絕連線"
  stop_gate $g
done
echo "MCP SUMMARY pass=$P fail=$F"
[ "$F" = 0 ]
