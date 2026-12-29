#!/bin/bash
# 從零建立 AI憲法 demo VM：下載 Debian 13 genericcloud 映像並核對 SHA512，產生 ssh 金鑰與 cloud-init 種子，
# 開機後把本 repo 複製進 VM，apt-get update，執行 gate/setup.sh，放入示範腳本，最後關機。
# 需要：qemu-system-x86_64、qemu-img、ssh、scp、ssh-keygen、curl、python3、tar。
# 可覆寫：DEMO_WORKDIR、DEMO_PORT、QEMU、QEMU_IMG（見 demo-common.sh）；DEBIAN_IMAGE_BASE 映像來源網址。
set -eu
source "$(dirname "${BASH_SOURCE[0]}")/demo-common.sh"
IMG=debian-13-genericcloud-amd64.qcow2
BASE_URL=${DEBIAN_IMAGE_BASE:-https://cloud.debian.org/images/cloud/trixie/latest}

need "$QEMU" "請先安裝 qemu（Debian/Ubuntu：sudo apt-get install qemu-system-x86）"
need "$QEMU_IMG" "請先安裝 qemu-utils（Debian/Ubuntu：sudo apt-get install qemu-utils）"
for t in ssh scp ssh-keygen curl python3 tar sha512sum; do need "$t" "請先安裝。"; done
if vm_running; then echo "demo VM 正在執行，請先 bash $DEMO_DIR/demo-stop.sh"; exit 1; fi
if [ -f "$DISK" ] && [ "${DEMO_FORCE:-0}" != 1 ]; then
  echo "$DISK 已存在。要重建請設 DEMO_FORCE=1（會刪除現有 demo 磁碟）"; exit 1
fi
mkdir -p "$WORK"; chmod 700 "$WORK"

echo "== 1. 下載 Debian 13 genericcloud 映像並核對 SHA512SUMS =="
if [ ! -f "$WORK/$IMG" ]; then curl -fsSL -o "$WORK/$IMG.part" "$BASE_URL/$IMG" && mv "$WORK/$IMG.part" "$WORK/$IMG"; fi
curl -fsSL -o "$WORK/SHA512SUMS" "$BASE_URL/SHA512SUMS"
( cd "$WORK" && grep " $IMG\$" SHA512SUMS > SHA512SUMS.img && [ -s SHA512SUMS.img ] && sha512sum -c SHA512SUMS.img )

echo "== 2. 產生本機 ssh 金鑰（只用於這台 demo VM）=="
[ -f "$KEY" ] || ssh-keygen -q -t ed25519 -N '' -C messiahs-demo -f "$KEY"

echo "== 3. 建立 cloud-init 種子 ISO =="
mkdir -p "$WORK/seed"
{
  echo '#cloud-config'
  echo 'users:'
  echo '  - name: root'
  echo '    ssh_authorized_keys:'
  echo "      - $(cat "$KEY.pub")"
  echo 'ssh_pwauth: false'
} > "$WORK/seed/user-data"
printf 'instance-id: messiahs-demo-%s\nlocal-hostname: messiahs-demo\n' "$(date +%s)" > "$WORK/seed/meta-data"
python3 "$DEMO_DIR/mkiso.py" "$SEED" CIDATA "$WORK/seed/user-data" "$WORK/seed/meta-data"

echo "== 4. 建立 demo 磁碟並開機 =="
rm -f "$DISK"
( cd "$WORK" && "$QEMU_IMG" create -q -f qcow2 -F qcow2 -b "$IMG" demo.qcow2 )   # 底圖用相對路徑，整個資料夾可搬移
bash "$DEMO_DIR/demo-start.sh"

echo "== 5. 複製 repo 進 VM =="
ssh_vm 'rm -rf /root/Messiahs && mkdir -p /root/Messiahs'
tar -C "$REPO_DIR" --exclude=./.git --exclude=./demo/.work --exclude=__pycache__ -cf - . | ssh_vm 'tar -C /root/Messiahs -xf -'
ssh_vm 'cd /root/Messiahs && ls && sha256sum gate/*.py gate/*.sh'

echo "== 6. apt-get update，執行 gate/setup.sh =="
ssh_vm 'apt-get update >/dev/null 2>&1 || apt-get update; DEBIAN_FRONTEND=noninteractive apt-get install -y nftables tcpdump >/dev/null; cd /root/Messiahs/gate && sh setup.sh'

echo "== 7. 放入示範腳本並確認狀態 =="
scp_vm "$DEMO_DIR/demo-guest.sh" root@127.0.0.1:/usr/local/sbin/aigate-demo.sh
ssh_vm 'chmod 700 /usr/local/sbin/aigate-demo.sh; auditctl -s | head -1; auditctl -l; ls -ld /var/log/audit; ls -l /var/log/audit; id aiagent; id aigate'

echo "== 8. 關機 =="
bash "$DEMO_DIR/demo-stop.sh"
echo "完成。接著：bash $DEMO_DIR/demo-start.sh && bash $DEMO_DIR/demo-run.sh"
