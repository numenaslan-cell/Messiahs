#!/bin/bash
# 從主機執行 demo VM 內的示範，接著執行同帳號繞過測試（demo/bypass-test.sh）
set -u
source "$(dirname "${BASH_SOURCE[0]}")/demo-common.sh"
if ! ssh_vm true 2>/dev/null; then echo "demo VM 未啟動或 ssh 尚未就緒，請先執行：bash $DEMO_DIR/demo-start.sh"; exit 1; fi
# 每次都放入 repo 內最新的示範腳本
scp_vm "$DEMO_DIR/demo-guest.sh" root@127.0.0.1:/usr/local/sbin/aigate-demo.sh >/dev/null || { echo "無法複製示範腳本到 VM"; exit 1; }
ssh_vm 'sh /usr/local/sbin/aigate-demo.sh'
rc=$?
echo
echo "########## 同帳號繞過測試 ##########"
scp_vm "$DEMO_DIR/bypass-test.sh" "$DEMO_DIR/test-guard.sh" root@127.0.0.1:/root/ >/dev/null || { echo "無法複製繞過測試到 VM"; exit 1; }
ssh_vm 'AIGATE_TEST=1 bash /root/bypass-test.sh'
brc=$?
[ $rc -eq 0 ] && [ $brc -eq 0 ]
