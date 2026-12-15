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
echo "隔離完成。AI 只能用 aiagent 帳號，且不可給它 sudo。啟動："
echo "sudo -u aigate python3 -B /opt/aigate/gate_strict.py /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock"
