# 共用設定。可用環境變數覆寫：
#   DEMO_WORKDIR  VM 磁碟、金鑰、種子 ISO、紀錄的存放位置（預設 demo/.work，已被 .gitignore 排除）
#   DEMO_PORT     主機上轉接到 VM ssh 的埠（預設 2223）
#   QEMU          qemu 執行檔（預設 qemu-system-x86_64）
#   QEMU_IMG      qemu-img 執行檔（預設 qemu-img）
#   QEMU_DATADIR  qemu 的資料目錄（只有 qemu 找不到 BIOS 時才需要；多個目錄用 : 分隔）
DEMO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO_DIR=$(cd "$DEMO_DIR/.." && pwd)
WORK=${DEMO_WORKDIR:-$DEMO_DIR/.work}
PORT=${DEMO_PORT:-2223}
QEMU=${QEMU:-qemu-system-x86_64}
QEMU_IMG=${QEMU_IMG:-qemu-img}
DISK=$WORK/demo.qcow2
KEY=$WORK/vmkey
SEED=$WORK/seed.iso
PIDF=$WORK/qemu.pid
MON=/tmp/messiahs-demo-$PORT-mon.sock
ssh_vm() { ssh -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=3 -p "$PORT" root@127.0.0.1 "$@"; }
scp_vm() { scp -i "$KEY" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -P "$PORT" "$@"; }
vm_running() { [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF")" 2>/dev/null && tr '\0' ' ' < "/proc/$(cat "$PIDF")/cmdline" | grep -q "$DISK"; }
need() { command -v "$1" >/dev/null 2>&1 || { echo "找不到 $1。$2"; exit 1; }; }
