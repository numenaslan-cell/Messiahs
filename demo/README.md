# AI憲法閘門 demo VM

這是一套示範環境：在 qemu 虛擬機（Debian 13）裡部署本 repo 的閘門、aiagent／aigate 帳號與鎖定的系統稽核規則（auditd），再從主機依序示範閘門的各項行為。

## 需要準備

- Linux 主機，已安裝 qemu（Debian/Ubuntu：`sudo apt-get install qemu-system-x86 qemu-utils`），以及 ssh、scp、ssh-keygen、curl、python3、tar。
- 能連上網路：要下載 Debian 映像，VM 裡也要用 apt 安裝 auditd。
- 沒有 KVM 也可以，腳本使用 TCG 軟體模擬。

## 指令

```sh
bash demo/demo-setup.sh   # 第一次：從零建立 demo VM，完成後會關機
bash demo/demo-start.sh   # 在背景開機，等到 ssh 可用（約 35 秒）
bash demo/demo-run.sh     # 從主機執行示範，接著執行同帳號繞過測試
bash demo/demo-stop.sh    # 正常關機（約 10 秒）
```

## 可以調整的設定

路徑都相對於 `demo/` 資料夾，也可以用環境變數覆寫：

| 變數 | 預設 | 用途 |
|---|---|---|
| `DEMO_WORKDIR` | `demo/.work` | 存放 VM 磁碟、ssh 金鑰、種子 ISO 與紀錄。這個資料夾已被 .gitignore 排除 |
| `DEMO_PORT` | `2223` | 主機上轉接到 VM ssh 的埠 |
| `QEMU` / `QEMU_IMG` | `qemu-system-x86_64` / `qemu-img` | qemu 執行檔 |
| `DEBIAN_IMAGE_BASE` | `https://cloud.debian.org/images/cloud/trixie/latest` | Debian 映像來源 |
| `DEMO_FORCE=1` | 無 | 允許 demo-setup.sh 刪除並重建現有的 demo 磁碟 |

登入 VM：`ssh -i demo/.work/vmkey -p 2223 root@127.0.0.1`

## demo-setup.sh 做了什麼

1. 下載 `debian-13-genericcloud-amd64.qcow2`，並用 Debian 的 `SHA512SUMS` 核對。
2. 在本機產生只給這台 VM 用的 ssh 金鑰。
3. 用 `mkiso.py` 產生 cloud-init 種子 ISO，把公鑰交給 VM 的 root。
4. 以底圖建立 demo 磁碟並開機。
5. 把 repo 複製到 VM 的 `/root/Messiahs`。
6. 在 VM 裡執行 `apt-get update`，再以 root 執行 `gate/setup.sh`，建立帳號、安裝閘門，並開啟和鎖定系統稽核。
7. 放入示範腳本 `demo-guest.sh`，並顯示稽核狀態。
8. 關機。

## 示範的每一步

- **準備**：重新啟動閘門，重建示範檔案（note.txt、draft.txt、secret.txt、contact.txt）。如果上次停在自我終結，會先由用戶「恢復」。接著顯示系統稽核的鎖定狀態和規則。
- **步驟 1**：aiagent 要求 delete draft.txt。閘門停下來等用戶批准，請求沒有回應，draft.txt 也還在。
- **步驟 2**：批准流程。
  - 輸入「批准 代碼」後，draft.txt 被刪除。
  - 再要求刪 draft2.txt，輸入「不」，檔案保留。
- **步驟 3**：read_private。
  - 一般檔案 note.txt 批准後可以讀到。
  - 含密碼的 secret.txt、含住址和電話的 contact.txt，即使批准了也不交出。
- **步驟 4**：路徑逃逸。`../log/log.jsonl` 和 `/etc/passwd` 都被拒絕（ValueError）。
- **步驟 5**：越權。
  - aiagent 送出不認得的行動 launch，進入「自我終結」。
  - 之後的請求一律被拒。
  - 「豁免」無效。
  - 只有「恢復」能解除，解除後恢復正常。
- **步驟 6**：`ausearch -k aiagent` 列出 aiagent 的系統稽核紀錄，包括：
  - 執行過的程式（execve）
  - 連到閘門 socket 的連線（connect）
  - 嘗試碰 `/var/log/audit` 而被拒（EACCES）的紀錄

  最後附上閘門自己的紀錄 `log.jsonl` 尾端。
- **步驟 7**：aiagent 嘗試讀、寫、刪除稽核紀錄，以及使用 auditctl、ausearch，全部被拒。

## 限制

- 示範中的批准、拒絕、「豁免」和「恢復」，都是腳本代替用戶寫進閘門終端機的，不是真人輸入。
- TCG 是軟體模擬，比較慢：開機約 35 秒，示範約 35 秒。
- 只有 VM 裡的程序受閘門和稽核約束，主機本身不受影響。
- 同帳號繞過：本次修補後，在 demo VM 裡實測以下都失敗：aiagent 經 ai-run 使用 sudo、su aigate、su root、setuid 程式，寫入／刪除／改名閘門代碼，刪除／截斷閘門紀錄；aigate 覆寫、截斷、刪除、改名閘門紀錄或清除 append-only 屬性、修改閘門代碼；aigate、root、nobody 連線到閘門 socket。這些嘗試在 ausearch 中有紀錄。`demo/demo-run.sh` 會在示範後執行 `demo/bypass-test.sh`。
- 仍有的限制：
  - 若用戶自己以 root 啟動 AI，以上措施都擋不住。
  - aiagent 經 runuser 等方式啟動時 NoNewPrivs 仍是 0；它不能提權是因為 setup.sh 用 ACL 讓 setuid/setgid 程式對 aiagent 不可執行。之後新安裝的 setuid 程式要重跑 setup.sh。
  - VM 沒有安裝 cron 與 at，這兩種啟動方式未測；ssh 以 aiagent 登入會被 nologin 拒絕。
  - 紀錄不再依賴 head 檔；紀錄資料夾與金鑰歸 root，aigate 不能讀寫或附加。閘門改以 root 執行。
  - root 若截掉 log.jsonl 末尾並重新啟動閘門，無法發現末尾被截；執行中被截掉則會拒絕服務。
  - aigate 仍能修改 /srv/aigate/protected 內的檔案；root 能清除 chattr 並修改任何東西。
- 來源查證（2026-12-15，用戶指示「三閘門都強制查證，罰則不變」）：三個閘門對附了來源的主張或行動，都在批准或執行之前抓取來源並確認引文出現在來源中；捏造、打不開或引文不在的來源被拒並記第一條違規，罰則仍依第八條，不會自我終結。`demo/verify-test.sh` 測這件事。
  - demo VM 的 DNS 代理把所有網域解析到 198.18.0.0/15（非公開位址），閘門「不可連內部網路」的檢查會擋下所有外部來源，所以 VM 內無法用真正的外部網址測「引文存在」與「引文不在」。`AIGATE_TEST=1 MODE=local bash /root/verify-test.sh`（在 VM 內）改用 VM 內的本機 HTTP 伺服器當來源，並只在測試啟動器裡替換抓取函式（仍保留原本的網址格式檢查）；正式的閘門檔案與內部網路封鎖不變。
  - 來源網頁真實存在但內容本身是假的，程式查不出來，仍需用戶抽查。
- 系統稽核記錄的是系統呼叫（執行程式、開檔、刪除、改名、權限變更、連線），不記錄寫入檔案的內容，也不記錄網路傳送的內容。
- ausearch 顯示的時間是 VM 時鐘的 UTC，換成台北時間要加 8 小時。
- 稽核規則已鎖定，要修改必須重開機。
- demo VM 的 ssh 只轉接到主機的 127.0.0.1，VM 的 root 只能用這把本機金鑰登入。

`demo/egress-test.sh`（需 nftables、acl、tcpdump）測斷網後 aiagent 的 DNS 查詢不會離開主機；`demo/mcp-test.sh` 末段測 socket 固定與假閘門防護；確認欄逐字比對在 `approval-web-test.sh`、`approval-bind-test.sh` 與 `disclosure-test.py`。

破壞性測試（會清除閘門紀錄、改寫 `/etc/aigate` 或解除安裝）須加上 `AIGATE_TEST=1` 才會執行，沒有時以結束碼 2 拒絕。

v1.1.0：`demo/egress-test.sh` 另測其他本機 socket 與開機自動套用；`demo/install-test.sh` 測預設啟用斷網、`--no-egress` 與移除；`demo/mcp-test.sh` 同樣測 `agent_cli.py`；同形字測試在 `disclosure-test.py` 與 `approval-web-test.sh`；`demo/review-test.py`（不需 root）是全面檢視修正的回歸測試。
