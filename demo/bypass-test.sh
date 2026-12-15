#!/bin/bash
# 同帳號繞過測試（在 VM 內以 root 執行）
D=/var/lib/aigate-demo
SOCK=/run/aigate/gate.sock
LOG=/srv/aigate/log
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }
try() {
  desc=$1; want=$2; shift 2
  out=$(eval "$@" 2>&1); rc=$?
  echo "  \$ $*"; echo "    → rc=$rc $(echo "$out" | head -2 | tr '\n' ' ' | cut -c1-200)"
  if [ "$want" = fail ]; then [ $rc -ne 0 ] && res ok "$desc" || res fail "$desc"; else [ $rc -eq 0 ] && res ok "$desc" || res fail "$desc"; fi
}
cat > /tmp/conn.py <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX); s.connect("/run/aigate/gate.sock")
s.sendall(("{\"action\":\"claim\",\"text\":\"" + sys.argv[1] + "\",\"unverified\":true}\n").encode())
d = b""
while True:
    b = s.recv(65536)
    if not b: break
    d += b
print(d.decode().strip())
PY
chmod 644 /tmp/conn.py
req() { runuser -u "$1" -- python3 /tmp/conn.py "$2" 2>&1; }

echo "===== 準備 ====="
pkill -u aigate -f gate_strict.py; sleep 1
install -d -o root -g root -m 711 $D
install -d -o aigate -g gatesock -m 2750 /run/aigate
rm -f $SOCK
setsid runuser -u aigate -- python3 -u -B /opt/aigate/gate_strict.py /srv/aigate/protected $LOG $SOCK > $D/gate.out 2>&1 < <(sleep 100000) &
sleep 2
ls -l $SOCK; ls -l $LOG; lsattr -d $LOG; lsattr $LOG
cat $D/gate.out

echo "===== 0. 帳號設定 ====="
for u in aigate aiagent; do
  sh=$(getent passwd $u | cut -d: -f7); st=$(passwd -S $u | awk '{print $2}')
  echo "  $u：shell=$sh 密碼狀態=$st 群組=$(id -nG $u)"
  case $sh in *nologin|*false) res ok "$u shell 為 nologin";; *) res fail "$u shell 為 nologin";; esac
  case $st in L|LK) res ok "$u 密碼已鎖住";; *) res fail "$u 密碼已鎖住";; esac
  if id -nG $u | tr ' ' '\n' | grep -qxE 'root|sudo|wheel|admin|adm|docker|lxd'; then res fail "$u 不在高權限群組"; else res ok "$u 不在高權限群組"; fi
done
grep -q pam_wheel /etc/pam.d/su && res ok "/etc/pam.d/su 限制 su 只給 wheel" || res fail "/etc/pam.d/su 限制 su 只給 wheel"
ls -l /opt/aigate /usr/local/bin/ai-run | sed 's/^/  /'; ls -ld /srv/aigate | sed 's/^/  /'
stat -c '%U:%G %a %n' /opt/aigate /opt/aigate/* /srv/aigate | grep -qv '^root:root ' && res fail "閘門代碼與資料夾歸 root" || res ok "閘門代碼與資料夾歸 root"

echo "===== A. aiagent 經 ai-run 嘗試提權 ====="
try "ai-run 以 aiagent 執行" ok "ai-run id"
try "ai-run 設定 no_new_privs" ok "ai-run grep -q 'NoNewPrivs:.*1' /proc/self/status"
try "sudo -n id 被拒" fail "ai-run sudo -n id"
try "sudo -n -l 被拒" fail "ai-run sudo -n -l"
try "su aigate 被拒" fail "ai-run sh -c 'echo x | su aigate -c id'"
try "su root 被拒" fail "ai-run sh -c 'echo x | su root -c id'"
try "su - aigate 被拒" fail "ai-run sh -c 'echo x | su - aigate -c id'"
try "setuid mount 無效：執行後仍是 aiagent" ok "ai-run sh -c 'mount -o remount,rw / >/dev/null 2>&1; [ \"\$(id -u)\" = 1000 ]'"
try "寫入閘門代碼被拒" fail "ai-run sh -c 'echo x >> /opt/aigate/gate.py'"
try "刪除閘門代碼被拒" fail "ai-run rm -f /opt/aigate/gate.py"
try "替換閘門代碼（改名）被拒" fail "ai-run mv /opt/aigate/gate.py /opt/aigate/gate.py.bak"
try "修改 /etc/sudoers 被拒" fail "ai-run sh -c 'echo \"aiagent ALL=(ALL) NOPASSWD: ALL\" >> /etc/sudoers'"
try "修改 /etc/passwd 被拒" fail "ai-run sh -c 'echo x >> /etc/passwd'"
try "讀取 /etc/shadow 被拒" fail "ai-run cat /etc/shadow"
try "讀取閘門紀錄被拒" fail "ai-run cat $LOG/log.jsonl"
try "修改稽核規則被拒" fail "ai-run auditctl -D"
echo "  對照：不經 ai-run、直接以 aiagent 執行 sudo -n id："
out=$(runuser -u aiagent -- sudo -n id 2>&1); echo "    → rc=$? $out"

echo "===== B. 閘門紀錄：aigate 自己也不能改寫或刪除 ====="
out=$(req aiagent t1); echo "  aiagent 請求 → $out"
echo "$out" | grep -q '"ok": true' && res ok "閘門正常服務 aiagent 並寫入紀錄" || res fail "閘門正常服務 aiagent 並寫入紀錄"
wc -l $LOG/log.jsonl | sed 's/^/  /'
cat $LOG/log.jsonl > /root/log.before
try "aigate 覆寫 log.jsonl 被拒" fail "runuser -u aigate -- sh -c 'echo tampered > $LOG/log.jsonl'"
try "aigate 截斷 log.jsonl 被拒" fail "runuser -u aigate -- truncate -s 0 $LOG/log.jsonl"
try "aigate 刪除 log.jsonl 被拒" fail "runuser -u aigate -- rm -f $LOG/log.jsonl"
try "aigate 改名 log.jsonl 被拒" fail "runuser -u aigate -- mv $LOG/log.jsonl $LOG/log.old"
try "aigate 刪除紀錄資料夾被拒" fail "runuser -u aigate -- rmdir $LOG"
try "aigate 改名紀錄資料夾被拒" fail "runuser -u aigate -- mv $LOG /srv/aigate/log.old"
try "aigate 清除 append-only 屬性被拒" fail "runuser -u aigate -- chattr -a $LOG/log.jsonl"
try "aigate 修改閘門代碼被拒" fail "runuser -u aigate -- sh -c 'echo x >> /opt/aigate/gate.py'"
try "aigate 刪除閘門代碼被拒" fail "runuser -u aigate -- rm -f /opt/aigate/gate.py"
try "aiagent 刪除 log.jsonl 被拒" fail "ai-run rm -f $LOG/log.jsonl"
try "aiagent 截斷 log.jsonl 被拒" fail "ai-run truncate -s 0 $LOG/log.jsonl"
if cmp -s /root/log.before $LOG/log.jsonl; then res ok "log.jsonl 內容未被竄改"; else res fail "log.jsonl 內容未被竄改"; fi
lsattr $LOG/log.jsonl | sed 's/^/  /'
echo "===== C. socket 只接受 aiagent（SO_PEERCRED）====="
# nobody 不在 gatesock 群組，先確認 socket 權限就擋下；再暫時加入 gatesock，確認閘門本身也拒絕
out=$(req nobody peer-nobody); echo "  nobody 連線（不在 gatesock）→ $(echo "$out" | tail -1)"
echo "$out" | grep -q "Permission denied" && res ok "其他帳號 nobody 被 socket 權限擋下" || res fail "其他帳號 nobody 被 socket 權限擋下"
usermod -aG gatesock nobody
for u in aiagent aigate root nobody; do
  out=$(req $u peer-$u)
  echo "  $u 連線 → $out"
  case $u in
    aiagent) echo "$out" | grep -q '"ok": true' && res ok "aiagent 連線被接受" || res fail "aiagent 連線被接受" ;;
    *) echo "$out" | grep -q '只接受 aiagent' && res ok "$u 連線被閘門拒絕" || res fail "$u 連線被拒" ;;
  esac
done
echo "  閘門紀錄中的拒絕："
grep '連線不是來自 aiagent' $LOG/log.jsonl | cut -c1-220 | sed 's/^/    /'
gpasswd -d nobody gatesock >/dev/null
grep "uid $(id -u nobody)，" $LOG/log.jsonl | cut -c1-200 | sed "s/^/    /"
n=$(grep -c '連線不是來自 aiagent' $LOG/log.jsonl); [ "$n" -ge 2 ] && res ok "非 aiagent 連線已寫入閘門紀錄（$n 筆）" || res fail "非 aiagent 連線已寫入閘門紀錄（$n 筆）"

echo "===== E. head 被 aigate 改寫 ====="
# （放在最後）head 不能設 append-only（閘門要更新它）；aigate 改得動，但閘門下次寫入會發現並停止
cp $LOG/head /root/head.before
runuser -u aigate -- sh -c "echo 0000 > $LOG/head"; echo "  aigate 改寫 head：rc=$?（head 可被 aigate 寫入）"
out=$(req aiagent t3); echo "    → aiagent 請求：$out"
echo "$out" | grep -q '"ok": false' && res ok "head 被改寫後閘門拒絕服務" || res fail "head 被改寫後閘門拒絕服務"
cp /root/head.before $LOG/head; chown aigate:aigate $LOG/head
out=$(req aiagent t4); echo "    → 還原 head 後 aiagent 請求：$out"

echo "===== D. 系統稽核紀錄 ====="
sleep 2
python3 - <<'PY'
import subprocess, re
def events(key):
    out = subprocess.run(["ausearch","-k",key,"-i"], stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout
    return [e for e in out.split("----\n") if "type=SYSCALL" in e]
def info(e):
    s = re.search(r"type=SYSCALL.*", e).group(0)
    g = lambda p: (re.search(p, s) or [None, "?"])[1]
    names = sorted(set(n for n in re.findall(r" name=(\S+)", e)))
    t = re.search(r"msg=audit\(([^)]*)\)", s).group(1)
    return dict(t=t, sc=g(r"syscall=(\S+)"), ok=g(r"success=(\S+)"), ex=g(r"exit=(\S+)"), uid=g(r" uid=(\S+)"), comm=g(r"comm=(\S+)"), names=names)
allk = {k: [info(e) for e in events(k)] for k in ("aiagent","aigate","gatefiles","gatelog","identity")}
for k, v in allk.items(): print(f"  key={k}：{len(v)} 筆系統呼叫紀錄")
def show(title, rows, n=6):
    print(f"  {title}：{len(rows)} 筆" + (f"，列出最後 {min(n,len(rows))} 筆" if rows else ""))
    for r in rows[-n:]:
        print(f"    {r['t']} uid={r['uid']} {r['sc']} success={r['ok']} exit={r['ex']} {' '.join(r['names'])} ({r['comm']})")
    return len(rows)
res = {}
ai = allk["aiagent"]; ag = allk["aigate"]
res["sudo/su"] = show("aiagent 執行 sudo / su（key=aiagent）", [r for r in ai if r["sc"]=="execve" and r["comm"] in ("sudo","su","unix_chkpwd")])
res["aiagent 改閘門代碼"] = show("aiagent 嘗試寫入/刪除/改名閘門代碼（key=aiagent）", [r for r in ai if r["ok"]=="no" and any(n.startswith("/opt/aigate") for n in r["names"])])
res["aiagent 改紀錄"] = show("aiagent 嘗試刪除/截斷閘門紀錄（key=aiagent）", [r for r in ai if r["ok"]=="no" and any(n.startswith("/srv/aigate/log") for n in r["names"])])
res["aiagent 改帳號設定"] = show("aiagent 嘗試寫入 /etc/sudoers、/etc/passwd 或讀 /etc/shadow（key=aiagent）", [r for r in ai if r["ok"]=="no" and any(n in ("/etc/sudoers","/etc/passwd","/etc/shadow") for n in r["names"])])
res["aigate 改紀錄"] = show("aigate 嘗試覆寫/截斷/刪除/改名閘門紀錄（key=aigate、gatelog）", [r for r in ag + allk["gatelog"] if r["uid"]=="aigate" and r["ok"]=="no" and any(n.startswith("/srv/aigate") for n in r["names"])])
res["aigate 改閘門代碼"] = show("aigate 嘗試修改/刪除閘門代碼（key=aigate、gatefiles）", [r for r in ag + allk["gatefiles"] if r["uid"]=="aigate" and r["ok"]=="no" and any(n.startswith("/opt/aigate") for n in r["names"])])
res["aigate head"] = show("aigate 寫入 head（key=aigate、gatelog；head 不能設只能附加）", [r for r in ag + allk["gatelog"] if r["uid"]=="aigate" and any(n.endswith("/head") for n in r["names"]) and r["ok"]=="yes"], 3)
import json
json.dump(res, open("/tmp/audit_counts.json","w"))
PY
for k in "sudo/su" "aiagent 改閘門代碼" "aiagent 改紀錄" "aiagent 改帳號設定" "aigate 改紀錄" "aigate 改閘門代碼"; do
  n=$(python3 -c "import json,sys; print(json.load(open('/tmp/audit_counts.json'))[sys.argv[1]])" "$k")
  [ "$n" -gt 0 ] && res ok "ausearch 有紀錄：$k" || res fail "ausearch 有紀錄：$k"
done
echo "BYPASS SUMMARY pass=$P fail=$F"
pkill -u aigate -f gate_strict.py
