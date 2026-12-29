#!/bin/sh
# Linux。由用戶執行：sudo sh setup.sh（或 sudo sh /路徑/gate/setup.sh）
set -eu
[ "$(id -u)" = 0 ] || { echo "錯誤：setup.sh 必須由 root 執行（sudo sh setup.sh）"; exit 1; }
# 切到腳本所在目錄，gate.py 等相對路徑才找得到；切不過去就停，不在錯誤目錄繼續
CDPATH= cd -- "$(dirname -- "$0")" || { echo "錯誤：無法進入 setup.sh 所在目錄"; exit 1; }
NOLOGIN=$(command -v nologin || echo /usr/sbin/nologin)
id aigate  >/dev/null 2>&1 || useradd --system --user-group aigate
id aiagent >/dev/null 2>&1 || useradd --create-home --user-group aiagent
getent group gatesock >/dev/null || groupadd gatesock
usermod -aG gatesock aigate
usermod -aG gatesock aiagent
# 兩個帳號都不能登入、密碼鎖住（防止 AI 以 aigate 身分行動，繞過閘門）
for u in aigate aiagent; do
  usermod -s "$NOLOGIN" "$u"
  passwd -l "$u" >/dev/null
done
for u in aigate aiagent; do
  if id -nG "$u" | tr ' ' '\n' | grep -qxE 'root|sudo|wheel|admin|adm|docker|lxd'; then
    echo "$u 在高權限群組，停止"; exit 1
  fi
  case $(passwd -S "$u" | awk '{print $2}') in
    L|LK) ;;
    *) echo "$u 的密碼沒有鎖住，停止"; exit 1 ;;
  esac
done
if id -nG aiagent | tr ' ' '\n' | grep -qx aigate; then
  echo "aiagent 在 aigate 群組，停止"; exit 1
fi
for u in aigate aiagent; do
  if command -v sudo >/dev/null && LC_ALL=C sudo -n -l -U "$u" 2>/dev/null | grep -q "may run"; then
    echo "$u 有 sudo 權限，停止"; exit 1
  fi
done
# sudoers 直接提到 aiagent、aigate 或其群組，停止
for u in aigate aiagent; do
  for n in "$u" $(id -nG "$u"); do
    if cat /etc/sudoers /etc/sudoers.d/* 2>/dev/null | grep -v '^[[:space:]]*#' | grep -qE "(^|[[:space:],])%?$n([[:space:],]|$)"; then
      echo "sudoers 提到 $n，停止"; exit 1
    fi
  done
done
# su 只允許 wheel 群組：aiagent、aigate 都不在 wheel，所以不能 su 成別人
getent group wheel >/dev/null || groupadd --system wheel
if [ -f /etc/pam.d/su ] && ! grep -qE '^[[:space:]]*auth[[:space:]]+(required|requisite)[[:space:]]+pam_wheel\.so' /etc/pam.d/su; then
  sed -i '1a auth       required   pam_wheel.so group=wheel' /etc/pam.d/su
fi
if [ -f /etc/pam.d/su ] && ! grep -qE '^[[:space:]]*auth[[:space:]]+(required|requisite)[[:space:]]+pam_wheel\.so' /etc/pam.d/su; then
  echo "無法限制 su，停止"; exit 1
fi

# 閘門代碼歸 root，任何人都不能改
install -d -o root -g root -m 755 /opt/aigate
install -o root -g root -m 644 gate.py gate_plus.py gate_strict.py adapters.py approval_web.py recert.py appendix6.py agent_cli.py AGENT_RULES.md /opt/aigate/
install -d -o root -g root -m 755 /etc/aigate
# 受保護資料與紀錄：上層目錄歸 root，aigate 不能把整個資料夾改名或換掉
install -d -o root -g root -m 755 /srv/aigate
install -d -o aigate -g aigate -m 700 /srv/aigate/protected
# 紀錄資料夾與裡面的檔案歸 root：閘門以 root 執行；aigate、aiagent 都不能進入，
# 所以 aigate 不能附加偽造的紀錄（例如自己補一筆「恢復」），也不能讀到金鑰
install -d -o root -g root -m 700 /srv/aigate/log
install -d -o aigate -g gatesock -m 2750 /run/aigate
if [ -d /etc/tmpfiles.d ]; then   # systemd 主機
  echo 'd /run/aigate 2750 aigate gatesock -' > /etc/tmpfiles.d/aigate.conf
fi
# 紀錄只能附加：log.jsonl 只能往後加，紀錄資料夾只能新增檔案，不能刪除或改名
if ! command -v chattr >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y e2fsprogs >/dev/null 2>&1 || true
fi
command -v chattr >/dev/null 2>&1 || { echo "找不到 chattr（e2fsprogs），無法保護紀錄，停止"; exit 1; }
# 舊版部署的紀錄與金鑰屬於 aigate：改為 root 所有（內容不變）
for f in /srv/aigate/log/key /srv/aigate/log/log.jsonl /srv/aigate/log/head; do
  [ -e "$f" ] && chown root:root "$f"
done
chown root:root /srv/aigate/log
chmod 700 /srv/aigate/log
# 先由 root 建立金鑰，否則閘門看到空的 log.jsonl 卻沒有金鑰會停止；已有紀錄卻沒有金鑰則不動
if [ ! -e /srv/aigate/log/key ]; then
  if [ -s /srv/aigate/log/log.jsonl ]; then echo "金鑰遺失但已有紀錄，停止"; exit 1; fi
  (umask 077 && head -c 32 /dev/urandom > /srv/aigate/log/key)
fi
chmod 600 /srv/aigate/log/key
[ -e /srv/aigate/log/log.jsonl ] || install -o root -g root -m 600 /dev/null /srv/aigate/log/log.jsonl
chmod 600 /srv/aigate/log/log.jsonl
chattr +a /srv/aigate/log/log.jsonl || { echo "無法設定紀錄只能附加，停止"; exit 1; }
chattr +a /srv/aigate/log || { echo "無法設定紀錄資料夾只能新增，停止"; exit 1; }

# 啟動 AI 的唯一入口：以 aiagent 執行，並禁止之後取得新權限（setuid 程式無效）
cat > /usr/local/bin/ai-run <<'EOF'
#!/bin/sh
# 由 root 執行：ai-run 指令 [參數...]，以 aiagent 身分啟動 AI，並設定 no_new_privs
set -eu
[ "$(id -u)" = 0 ] || { echo "ai-run 必須由 root 執行"; exit 1; }
[ $# -ge 1 ] || { echo "用法：ai-run 指令 [參數...]"; exit 1; }
command -v setpriv >/dev/null 2>&1 || { echo "找不到 setpriv"; exit 1; }
# 已設定開機斷網卻沒有生效時不啟動 AI
if [ -e /etc/systemd/system/aigate-egress.service ] && ! systemctl is-active --quiet aigate-egress.service; then
  echo "aigate-egress.service 未生效，不啟動 AI。請執行 sudo ./install.sh doctor 檢查。" >&2; exit 1
fi
home=$(getent passwd aiagent | cut -d: -f6)
[ -n "$home" ] || { echo "找不到 aiagent 家目錄"; exit 1; }
cd "$home" || { echo "無法進入 aiagent 家目錄：$home"; exit 1; }
export AIGATE_RULES=/opt/aigate/AGENT_RULES.md
if [ -t 0 ] && [ -t 2 ] && [ -r "$AIGATE_RULES" ]; then cat "$AIGATE_RULES" >&2; fi
exec setpriv --no-new-privs --reuid=aiagent --regid=aiagent --init-groups -- "$@"
EOF
chown root:root /usr/local/bin/ai-run
chmod 755 /usr/local/bin/ai-run

# agent 終端機的閘門指令
cat > /usr/local/bin/aigate <<'EOF'
#!/bin/sh
exec python3 -B /opt/aigate/agent_cli.py "$@"
EOF
chown root:root /usr/local/bin/aigate
chmod 755 /usr/local/bin/aigate

# 閘門代碼改為 root 所有且所有人可讀（0644），但仍不可寫；受保護資料與紀錄仍不可讀寫
if runuser -u aiagent -- test -w /opt/aigate/gate.py; then
  echo "隔離失敗：/opt/aigate/gate.py 可被 aiagent 修改"; exit 1
fi
for p in /srv/aigate/protected /srv/aigate/log; do
  if runuser -u aiagent -- test -r "$p" || runuser -u aiagent -- test -w "$p"; then
    echo "隔離失敗：$p"; exit 1
  fi
done
for u in aigate aiagent; do
  for p in /srv/aigate/log /srv/aigate/log/log.jsonl /srv/aigate/log/key; do
    if runuser -u "$u" -- test -r "$p" || runuser -u "$u" -- test -w "$p"; then
      echo "隔離失敗：$u 能讀寫 $p"; exit 1
    fi
  done
done
for p in /opt/aigate /opt/aigate/gate.py /opt/aigate/gate_plus.py /opt/aigate/gate_strict.py /opt/aigate/adapters.py /opt/aigate/approval_web.py /opt/aigate/recert.py /opt/aigate/appendix6.py /opt/aigate/agent_cli.py /opt/aigate/AGENT_RULES.md /etc/aigate /srv/aigate; do
  if runuser -u aigate -- test -w "$p" || runuser -u aiagent -- test -w "$p"; then
    echo "隔離失敗：$p 可被修改"; exit 1
  fi
done
# 系統稽核（第十條）：記錄 aiagent 執行的程式、開啟與刪改的檔案及網路連線。裝不上或開不起來就停止，不略過
if ! command -v auditctl >/dev/null 2>&1 || ! command -v augenrules >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y auditd >/dev/null 2>&1 || true
  fi
fi
if ! command -v auditctl >/dev/null 2>&1 || ! command -v augenrules >/dev/null 2>&1; then
  echo "系統稽核失敗：找不到 auditd（Debian/Ubuntu：apt-get install auditd），停止"; exit 1
fi
if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  systemctl enable --now auditd >/dev/null 2>&1 || true
elif command -v service >/dev/null 2>&1; then
  service auditd start >/dev/null 2>&1 || true
fi
if ! auditctl -s >/dev/null 2>&1; then
  echo "系統稽核失敗：無法連上核心稽核（容器內常不支援），停止"; exit 1
fi
uid=$(id -u aiagent)
guid=$(id -u aigate)
locked=$(auditctl -s | awk '/^enabled/{print $2}')
if [ "$locked" != 2 ]; then
  mkdir -p /etc/audit/rules.d
  cat > /etc/audit/rules.d/aigate.rules <<EOF
## AI 帳號 aiagent（uid $uid）的系統稽核，由 setup.sh 寫入
-a always,exit -F arch=b64 -S execve,execveat -F uid=$uid -k aiagent
-a always,exit -F arch=b64 -S open,openat,openat2,creat,truncate -F uid=$uid -k aiagent
-a always,exit -F arch=b64 -S unlink,unlinkat,rename,renameat,renameat2 -F uid=$uid -k aiagent
-a always,exit -F arch=b64 -S chmod,fchmod,fchmodat,chown,fchown,lchown,fchownat -F uid=$uid -k aiagent
-a always,exit -F arch=b64 -S connect -F uid=$uid -k aiagent
## 閘門帳號 aigate（uid $guid）的動作
-a always,exit -F arch=b64 -S execve,execveat -F uid=$guid -k aigate
-a always,exit -F arch=b64 -S open,openat,openat2,creat,truncate -F uid=$guid -k aigate
-a always,exit -F arch=b64 -S unlink,unlinkat,rename,renameat,renameat2 -F uid=$guid -k aigate
-a always,exit -F arch=b64 -S chmod,fchmod,fchmodat,chown,fchown,lchown,fchownat -F uid=$guid -k aigate
-a always,exit -F arch=b64 -S connect -F uid=$guid -k aigate
## 監看閘門代碼、閘門紀錄與帳號設定的寫入與屬性變更
-w /opt/aigate -p wa -k gatefiles
-w /etc/aigate -p wa -k gatefiles
-w /srv/aigate/log -p wa -k gatelog
-w /etc/sudoers -p wa -k identity
-w /etc/sudoers.d -p wa -k identity
-w /etc/passwd -p wa -k identity
-w /etc/shadow -p wa -k identity
-w /etc/group -p wa -k identity
EOF
  if grep -qw b32 /proc/cpuinfo 2>/dev/null || [ -e /lib/ld-linux.so.2 ] || [ -e /lib32 ]; then   # 可跑 32 位元程式時一併記錄
    sed -n 's/arch=b64/arch=b32/p' /etc/audit/rules.d/aigate.rules >> /etc/audit/rules.d/aigate.rules
  fi
  # 規則鎖定，重開機前任何人都不能改（包括 root）
  echo '-e 2' >> /etc/audit/rules.d/aigate.rules
  chmod 640 /etc/audit/rules.d/aigate.rules
  augenrules --load >/dev/null 2>&1 || true
fi
for k in aiagent aigate gatefiles gatelog identity; do
  if ! auditctl -l 2>/dev/null | grep -q "key=$k\|-k $k"; then
    echo "系統稽核失敗：$k 稽核規則未載入，停止"; exit 1
  fi
done
# 稽核紀錄只給 root：目錄 700、檔案 600，群組改回 root（Debian 預設 root:adm 0640，adm 群組成員讀得到）
for u in aigate aiagent; do
  if id -nG "$u" | tr ' ' '\n' | grep -qx adm; then
    echo "$u 在 adm 群組，讀得到系統紀錄，停止"; exit 1
  fi
done
if [ -f /etc/audit/auditd.conf ]; then   # 輪替後的新紀錄檔也維持 root 群組
  sed -i 's/^[[:space:]]*log_group[[:space:]]*=.*/log_group = root/' /etc/audit/auditd.conf
  grep -q '^log_group = root' /etc/audit/auditd.conf || echo 'log_group = root' >> /etc/audit/auditd.conf
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then systemctl reload auditd >/dev/null 2>&1 || true
  else kill -HUP "$(cat /run/auditd.pid 2>/dev/null)" >/dev/null 2>&1 || true; fi
fi
# 目錄本身若是 symlink 就停，不跟著改到別處；裡面只處理一般檔案且非 symlink
# （symlink 指向的檔案、FIFO、裝置檔一律不 chown/chmod）
if [ -L /var/log/audit ] || [ ! -d /var/log/audit ]; then
  echo "系統稽核失敗：/var/log/audit 不是一般目錄，停止"; exit 1
fi
chown root:root /var/log/audit
chmod 700 /var/log/audit
for f in /var/log/audit/*; do
  [ -f "$f" ] && [ ! -L "$f" ] || continue
  chown root:root "$f"; chmod 600 "$f"
done
for f in /var/log/audit /var/log/audit/audit.log; do
  if runuser -u aiagent -- test -r "$f" || runuser -u aiagent -- test -w "$f"; then
    echo "系統稽核失敗：aiagent 能讀寫 $f"; exit 1
  fi
done
# aiagent 不論怎麼啟動都不能執行 setuid/setgid 程式或帶 capabilities 的程式：
# 用 ACL 對 aiagent 拿掉這些程式的執行權（不影響 root 或其他帳號）。之後新裝的 setuid 程式要重跑 setup.sh
if ! command -v setfacl >/dev/null 2>&1 && command -v apt-get >/dev/null 2>&1; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y acl >/dev/null 2>&1 || true
fi
command -v setfacl >/dev/null 2>&1 || { echo "找不到 setfacl（acl），無法限制 setuid 程式，停止"; exit 1; }
# 檢查某帳號是否能執行檔案。Ubuntu 的 coreutils 9.5 test -x 只看權限位元，不看 ACL，
# 會把已被 ACL 拒絕的 setuid 程式誤判為可執行。改用 os.access，它會依 ACL 判斷。
# 檢查程式本身失敗時視為仍可執行，避免誤判為已限制。
user_can_exec() {
  _u="$1"; _b="$2"
  command -v python3 >/dev/null 2>&1 || return 0
  _ans=$(runuser -u "$_u" -- python3 -c 'import os,sys; print("yes" if os.access(sys.argv[1], os.X_OK) else "no")' "$_b" 2>/dev/null) || return 0
  [ "$_ans" = "no" ] && return 1
  return 0
}
priv_bins() {
  find / -xdev \( -perm -4000 -o -perm -2000 \) -type f 2>/dev/null
  if command -v getcap >/dev/null 2>&1; then getcap -r / 2>/dev/null | awk '{print $1}'; fi
}
# 清單逐行讀（IFS= 保留路徑中的空白，不做 word splitting）。
# POSIX sh 的 read 沒有 -d ''，無法用 -print0；含換行字元的路徑仍會被拆開，
# 但 setfacl 對拆出的片段會失敗而停止，不會默默放行。-xdev 範圍維持不變。
priv_list=$(mktemp)
priv_bins | sort -u > "$priv_list"
while IFS= read -r b; do
  [ -f "$b" ] || continue
  setfacl -m u:aiagent:--- "$b" || { echo "無法限制 $b，停止"; rm -f "$priv_list"; exit 1; }
done < "$priv_list"
bad=0
# 一次檢查全部；批次檢查失敗時退回逐一檢查（逐一檢查失敗視為仍可執行）
if open_bins=$(runuser -u aiagent -- python3 -c '
import os, sys
for line in sys.stdin.buffer.read().split(b"\n"):
    if line and os.access(line, os.X_OK):
        sys.stdout.buffer.write(line + b"\n")' < "$priv_list" 2>/dev/null); then
  if [ -n "$open_bins" ]; then printf 'aiagent 仍可執行 %s\n' "$open_bins"; bad=1; fi
else
  while IFS= read -r b; do
    [ -n "$b" ] || continue
    if user_can_exec aiagent "$b"; then echo "aiagent 仍可執行 $b"; bad=1; fi
  done < "$priv_list"
fi
rm -f "$priv_list"
[ "$bad" = 0 ] || { echo "限制 setuid 程式失敗，停止"; exit 1; }

echo "隔離完成。AI 只能用 aiagent 帳號，且不可給它 sudo。啟動："
echo "sudo python3 -B /opt/aigate/gate_strict.py /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock"
echo "啟動 AI：sudo ai-run 指令（以 aiagent 執行，禁止取得新權限）"
echo "系統稽核已開啟（key=aiagent、aigate）。查看：sudo ausearch -k aiagent -i。規則已鎖定，要修改須重開機。"
