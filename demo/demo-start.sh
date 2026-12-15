#!/bin/bash
# 啟動 AI憲法 demo VM（背景執行），等到 ssh 可用
set -u
source "$(dirname "${BASH_SOURCE[0]}")/demo-common.sh"
need "$QEMU" "請先安裝 qemu（Debian/Ubuntu：sudo apt-get install qemu-system-x86）"
[ -f "$DISK" ] && [ -f "$KEY" ] && [ -f "$SEED" ] || { echo "尚未建立 demo VM，請先執行：bash $DEMO_DIR/demo-setup.sh"; exit 1; }
t0=$(date +%s)
if vm_running; then
  echo "demo VM 已在執行（pid $(cat "$PIDF")）"
else
  mkdir -p "$WORK"
  rm -f "$MON"
  # QEMU_DATADIR：qemu 找不到 BIOS 時指定資料目錄（一般安裝的 qemu 不需要）
  LOPT=(); if [ -n "${QEMU_DATADIR:-}" ]; then IFS=: read -r -a _dirs <<< "$QEMU_DATADIR"; for d in "${_dirs[@]}"; do LOPT+=(-L "$d"); done; fi
  nohup "$QEMU" "${LOPT[@]}" -machine pc -accel tcg -cpu max -smp 4 -m 2048 \
    -drive file="$DISK",if=virtio,format=qcow2 -drive file="$SEED",if=virtio,format=raw,readonly=on \
    -netdev user,id=n0,hostfwd=tcp:127.0.0.1:"$PORT"-:22 -device virtio-net-pci,netdev=n0 -display none \
    -chardev socket,id=mon,path="$MON",server=on,wait=off -monitor chardev:mon \
    -serial file:"$WORK/serial.log" -pidfile "$PIDF" > "$WORK/qemu.out" 2>&1 &
  echo "正在啟動 demo VM（TCG 模擬，約 40 秒）…"
fi
for i in $(seq 1 100); do
  if ssh_vm true 2>/dev/null; then
    echo "demo VM 已就緒，ssh 可用（等待 $(( $(date +%s) - t0 )) 秒）"
    ssh_vm 'echo "  系統稽核：$(auditctl -s | head -1 | tr -s " ")；aiagent uid=$(id -u aiagent)；閘門代碼：/opt/aigate"'
    echo "下一步：bash $DEMO_DIR/demo-run.sh"
    exit 0
  fi
  sleep 3
done
echo "等待 ssh 逾時，請看 $WORK/qemu.out 與 $WORK/serial.log"; exit 1
