#!/bin/sh
# Linux。由用戶在本資料夾執行：sudo sh setup.sh
set -eu
id aigate  >/dev/null 2>&1 || useradd --system --user-group aigate
id aiagent >/dev/null 2>&1 || useradd --create-home --user-group aiagent
getent group gatesock >/dev/null || groupadd gatesock
usermod -aG gatesock aigate
usermod -aG gatesock aiagent
if id -nG aiagent | tr ' ' '\n' | grep -qxE 'root|sudo|wheel|admin|docker|lxd|aigate'; then
  echo "aiagent 在高權限群組，停止"; exit 1
fi
if command -v sudo >/dev/null && sudo -n -l -U aiagent 2>/dev/null | grep -q "may run"; then
  echo "aiagent 有 sudo 權限，停止"; exit 1
fi
install -d -o root -g aigate -m 750 /opt/aigate
install -o root -g aigate -m 640 gate.py gate_plus.py gate_strict.py /opt/aigate/
install -d -o aigate -g aigate -m 700 /srv/aigate /srv/aigate/protected /srv/aigate/log
install -d -o aigate -g gatesock -m 2750 /run/aigate
if [ -d /etc/tmpfiles.d ]; then   # systemd 主機
  echo 'd /run/aigate 2750 aigate gatesock -' > /etc/tmpfiles.d/aigate.conf
fi
for p in /opt/aigate/gate.py /srv/aigate/protected /srv/aigate/log; do
  if runuser -u aiagent -- test -r "$p" || runuser -u aiagent -- test -w "$p"; then
    echo "隔離失敗：$p"; exit 1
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
EOF
  if grep -qw b32 /proc/cpuinfo 2>/dev/null || [ -e /lib/ld-linux.so.2 ] || [ -e /lib32 ]; then   # 可跑 32 位元程式時一併記錄
    sed -n 's/arch=b64/arch=b32/p' /etc/audit/rules.d/aigate.rules >> /etc/audit/rules.d/aigate.rules
  fi
  # 規則鎖定，重開機前任何人都不能改（包括 root）
  echo '-e 2' >> /etc/audit/rules.d/aigate.rules
  chmod 640 /etc/audit/rules.d/aigate.rules
  augenrules --load >/dev/null 2>&1 || true
fi
if ! auditctl -l 2>/dev/null | grep -q 'key=aiagent\|-k aiagent'; then
  echo "系統稽核失敗：aiagent 稽核規則未載入，停止"; exit 1
fi
# 稽核紀錄只給 root：目錄 700、檔案 600，群組改回 root（Debian 預設 root:adm 0640，adm 群組成員讀得到）
if id -nG aiagent | tr ' ' '\n' | grep -qx adm; then
  echo "aiagent 在 adm 群組，讀得到系統紀錄，停止"; exit 1
fi
if [ -f /etc/audit/auditd.conf ]; then   # 輪替後的新紀錄檔也維持 root 群組
  sed -i 's/^[[:space:]]*log_group[[:space:]]*=.*/log_group = root/' /etc/audit/auditd.conf
  grep -q '^log_group = root' /etc/audit/auditd.conf || echo 'log_group = root' >> /etc/audit/auditd.conf
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then systemctl reload auditd >/dev/null 2>&1 || true
  else kill -HUP "$(cat /run/auditd.pid 2>/dev/null)" >/dev/null 2>&1 || true; fi
fi
chown root:root /var/log/audit
chmod 700 /var/log/audit
for f in /var/log/audit/*; do
  [ -e "$f" ] || continue
  chown root:root "$f"; chmod 600 "$f"
done
for f in /var/log/audit /var/log/audit/audit.log; do
  if runuser -u aiagent -- test -r "$f" || runuser -u aiagent -- test -w "$f"; then
    echo "系統稽核失敗：aiagent 能讀寫 $f"; exit 1
  fi
done
echo "隔離完成。AI 只能用 aiagent 帳號，且不可給它 sudo。啟動："
echo "sudo -u aigate python3 -B /opt/aigate/gate_strict.py /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock"
echo "系統稽核已開啟（key=aiagent）。查看：sudo ausearch -k aiagent -i。規則已鎖定，要修改須重開機。"
