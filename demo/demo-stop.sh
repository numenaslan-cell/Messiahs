#!/bin/bash
# 正常關機 demo VM
set -u
source "$(dirname "${BASH_SOURCE[0]}")/demo-common.sh"
if ! vm_running; then echo "demo VM 沒有在執行"; rm -f "$PIDF"; exit 0; fi
pid=$(cat "$PIDF")
ssh_vm 'systemctl poweroff' >/dev/null 2>&1
for i in $(seq 1 60); do
  kill -0 "$pid" 2>/dev/null || { echo "demo VM 已關機"; rm -f "$PIDF"; exit 0; }
  sleep 2
done
echo "關機逾時，改由 qemu monitor 結束"
python3 -c 'import socket,sys; s=socket.socket(socket.AF_UNIX); s.connect(sys.argv[1]); s.sendall(b"quit\n")' "$MON" 2>/dev/null
sleep 3
if kill -0 "$pid" 2>/dev/null; then echo "仍在執行"; exit 1; else echo "demo VM 已停止"; rm -f "$PIDF"; fi
