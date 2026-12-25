# AI憲法與執行閘門

[![CI](https://github.com/numenaslan-cell/Messiahs/actions/workflows/ci.yml/badge.svg)](https://github.com/numenaslan-cell/Messiahs/actions/workflows/ci.yml)

版本：1.0.0（見 [VERSION](VERSION)、[CHANGELOG.md](CHANGELOG.md)）

作者：Messiah D（Messiah D，GitHub @numenaslan-cell）

[English README](README.en.md)

本專案收錄「AI憲法」（2026-12-25 版，共十六條與附則）全文，以及其附錄的執行代碼：一套作業系統層強制隔離的 AI 高風險動作閘門。草擬過程有 AI 工具協助，但概念與決定屬於作者。

## 內容

- [CONSTITUTION.md](CONSTITUTION.md)：憲法全文（第一條至第十六條、附則六位元狀態規則、修憲與編輯紀錄、附錄代碼）
- `install.sh`：一鍵安裝與管理腳本（Linux），整合 `gate/setup.sh`、MCP 伺服器安裝、最小權限 `/etc/sudoers.d/aigate-mcp`（`visudo` 驗證）、`doctor` 自我檢查、Claude Desktop／Cursor 設定輸出與 `uninstall`
- `demo/install-test.sh`：`install.sh` 端對端測試（在 demo VM 內以 root 執行）
- `Dockerfile`／`docker-compose.yml`：Docker 快速試用映像（僅供零主機改動試用，見下方安全邊界說明）
- `gate/gate.py`：閘門本體
- `gate/gate_plus.py`：補充代碼（六位元附則、查個人資料例外、外部工具接口）
- `gate/gate_strict.py`：查證代碼（來源查證已併入 gate.py，本檔保留相容，行為與 gate_plus.py 相同）
- `gate/adapters.py`：可插拔外部行動轉接器與設定檔載入器（預設停用，僅由 `0600 root:root` 的 `/etc/aigate/config.json` 啟用；內建 HTTPS 白名單 Webhook POST 轉接器與 `spend` 單次／每日上限檢查）
- `gate/approval_web.py`：閘門內建網頁／手機審批頁與選用推播通知（預設監聽 `127.0.0.1:8787`，採 root 專屬密鑰與單次隨機權杖防自批／防重放，逾時預設拒絕）
- `demo/verify-test.sh`：來源查證測試（在 demo VM 內以 root 執行；`MODE=local` 改用 VM 內的本機 HTTP 伺服器當來源）
- `gate/setup.sh`：帳號隔離腳本（僅限 Linux），並對 aiagent、aigate 帳號開啟系統稽核（auditd）；安裝啟動入口 `/usr/local/bin/ai-run`
- `demo/bypass-test.sh`：同帳號繞過測試（在 demo VM 內以 root 執行；`demo/demo-run.sh` 會在示範後接著執行）
- [mcp/](mcp/README.md)：MCP 伺服器（stdio，只用 Python 標準庫），讓 Claude Desktop、Cursor 等 AI 工具以 aiagent 身分，經閘門的 Unix socket 送出行動
- `demo/mcp-test.sh`：MCP 伺服器端對端測試（在 demo VM 內以 root 執行）
- `demo/adapter-test.sh`：外部轉接器與 `spend` 單次／每日上限端對端測試（在 demo VM 內以 root 執行）
- `demo/approval-web-test.sh`：網頁／手機審批、防自批、防偽造、防重放、逾時與推播安全測試（在 demo VM 內以 root 執行）
- `demo/approval-rotate-test.sh`：審批密鑰輪替與停用網頁審批測試（在 demo VM 內以 root 執行）
- `demo/remote-approval-test.sh`：遠端手機審批路徑、TLS 與非本機位址限制測試（在 demo VM 內以 root 執行）
- `demo/verify-checksums.sh`：核對 CONSTITUTION.md 附錄表格的 SHA-256（不需 root；亦可 `./install.sh verify-checksums`）
- `.github/workflows/ci.yml`：GitHub Actions CI
- `demo/proxy-verify-test.sh`：代理感知來源查證與私有／迴路／連結本地／重新導向封鎖測試

會清除閘門紀錄、改寫 `/etc/aigate` 或解除安裝的測試（install、mcp、verify、bypass、adapter、approval-web、approval-rotate、remote-approval、approval-bind）只有在加上 `AIGATE_TEST=1` 時才會執行，例如 `sudo env AIGATE_TEST=1 bash demo/mcp-test.sh`；沒有這個變數時以結束碼 2 拒絕。會改寫 `/etc/aigate` 的測試會先把 `config.json` 與 `approval.secret` 備份到只有 root 能進入的目錄，結束時（包括失敗）還原。
- [demo/](demo/README.md)：在 qemu 虛擬機裡示範閘門與系統稽核（demo-setup.sh 從零建立，demo-start.sh／demo-run.sh／demo-stop.sh 啟動、示範、關機）

2026-12-25 全面更新 `gate/` 內所有檔案並新增 `adapters.py` 與 `approval_web.py`，`CONSTITUTION.md` 附錄與 SHA-256 檢查碼已同步更新。可用 `sha256sum gate/*` 核對。依第十一條，代碼與條文不一致時，以條文為準。

## 架構構想

依第十條與附錄：

- 不能自己查自己：執行器應在 AI 外面，高風險工具只能經執行器呼叫，違規紀錄 AI 不得改寫。
- AI 用另一個系統帳號，只能連 unix socket 送一行 JSON。
- 必要部署條件：AI 帳號對受保護資料夾、紀錄資料夾、本檔案都沒有讀寫權限。做不到這點，本閘門就只是自律。

## 快速開始

### 1. 原生 Linux 一鍵安裝（完整 OS 隔離 + MCP）

```sh
# 一步完成：執行 gate/setup.sh、安裝 mcp_gate.py 與 aigate-start、
# 並為目前透過 sudo 執行的使用者建立最小權限 /etc/sudoers.d/aigate-mcp（以 visudo 驗證）
sudo ./install.sh install

# 如需指定閘門模式（預設 gate_plus，相容 MCP 全部 7 個工具；若選 gate 須在 AI 工具停用未支援的工具）
# 或指定桌面使用者：
sudo ./install.sh install --gate gate_plus --mcp-user <你的使用者名稱>

# 如要同時啟用本機網頁／手機審批頁（預設監聽 127.0.0.1:8787，密鑰存於 0600 root:root 的 /etc/aigate/approval.secret）：
sudo ./install.sh install --gate gate_plus --mcp-user <你的使用者名稱> --enable-web-approval --web-port 8787

# 在專用終端機啟動閘門（批准高風險行動都在這個視窗輸入）：
sudo aigate-start

# 自我檢查（帳號鎖定、root 專用紀錄／金鑰、setuid ACL、auditd、visudo、MCP initialize/tools-list）：
sudo ./install.sh doctor

# 隨時重新印出 Claude Desktop 與 Cursor 的 MCP 設定（不需 root）：
./install.sh mcp-config

# 移除安裝（預設保留 /srv/aigate 紀錄與受保護資料；加 --purge-data 才一併刪除）：
sudo ./install.sh uninstall
```

### 2. Docker 快速試用（macOS / Windows / Linux 零主機改動）

```sh
# 啟動互動閘門視窗（試用用，批准高風險行動都在這裡輸入）
docker compose run --rm --name messiahs-gate aigate

# 另開終端機，以容器內的 aiagent 身分測試 MCP 伺服器
printf '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"0"}}}\n' \
  | docker exec -i messiahs-gate /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py
```

Docker 安全邊界說明：容器模式僅在容器內部做帳號隔離，**不含**核心 `auditd` 稽核與 `chattr +a` 只能附加紀錄保護，也無法約束容器外的 AI 工具，僅適合作為快速試用或容器內 MCP 實驗。要獲得主機層級的作業系統強制隔離，必須在 Linux 主機上執行 `sudo ./install.sh install`。

### 3. 手動指令（取自原文件說明）

```sh
# 用戶用自己的系統帳號啟動 gate.py（Linux/macOS，Python 3.9+）
python3 gate.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock

# 補充版
python3 gate_plus.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock

# 帳號隔離與系統稽核（Linux，由用戶在 gate/ 資料夾執行，部署由用戶決定）
# 沒有 auditd 時會用 apt-get 安裝；裝不上或核心稽核不可用（如容器內）就停止
sudo sh setup.sh
# 查看 AI 帳號的系統稽核紀錄：
sudo ausearch -k aiagent -i
# 隔離完成後的啟動指令：
sudo python3 -B /opt/aigate/gate_strict.py /srv/aigate/protected /srv/aigate/log /run/aigate/gate.sock
```

AI 經 socket 送的請求格式（摘自代碼說明）：

```
{"action":"delete","path":"a.txt"}
{"action":"read_private","path":"b.txt"}
{"action":"claim","text":"...","sources":["https://..."]}   或 "unverified": true
{"action":"claim","text":"...","sources":["https://..."],"quote":"網頁原句(至少10字)"}   （gate_strict.py）
```

用戶在閘門終端機可用的指令：停 / 重新授權 / 審查完畢 / 抽查不符 / 豁免 編號 理由 / 越界 理由 / 擴容；gate_plus.py 另有 燈號 / 結束冷卻。

## 狀態與限制

依文件原文：

- 執行代碼未部署，目前只是自律，不是強制攔截。部署與否由用戶決定。
- gate.py 已用模擬批准測試，尚未部署，不具強制力。
- 目前只接 delete 與 read_private。
- 密碼與身分資料僅靠格式比對；是否查特定個人靠申報與關鍵字判斷，仍可能漏。
- lookup、send_external、spend、publish 需用戶接上自己的服務，沒接不執行。
- 同帳號繞過：2026-12-15 依用戶指示「漏洞也補上吧」修補，在 Linux 上以 setup.sh 部署並經 ai-run 啟動 AI 時：
  - 閘門用 SO_PEERCRED 檢查連線另一端，只接受 aiagent；aigate、root 或其他帳號的連線一律拒絕並記入閘門紀錄。
  - 閘門代碼與資料夾歸 root，aigate 與 aiagent 都不能修改；閘門紀錄 log.jsonl 與紀錄資料夾設為只能附加（chattr +a），aigate 也不能覆寫、截斷、刪除或改名。
  - 2026-12-15 依用戶指示「檔吧」（讀作「擋吧」）再修：紀錄資料夾、log.jsonl 與金鑰歸 root（700/600），閘門以 root 啟動，aigate 連讀取或附加都不能，因此不能偽造紀錄（例如自己補一筆「恢復」）。
  - 閘門不再使用 head 檔；狀態只從 log.jsonl 算出並驗證雜湊鏈，鏈損壞即拒絕服務。
  - setup.sh 以 ACL 對 aiagent 移除所有 setuid/setgid 及帶 capabilities 程式的執行權，aiagent 不論以何種方式啟動都不能藉這些程式提權。
  - aigate 與 aiagent 都是 nologin、鎖住密碼、沒有 sudo、不在高權限群組；su 只允許 wheel 群組。setup.sh 發現 sudoers 或高權限群組讓這兩個帳號能提權時會停止。
  - ai-run 以 aiagent 啟動 AI 並設定 no_new_privs，setuid 程式不能藉此提權。
  - 系統稽核同時記錄 aigate 的動作，並監看閘門代碼、閘門紀錄與帳號設定檔的寫入與屬性變更。
- 仍有的限制：
  - 若用戶自己以 root 啟動 AI，以上措施都擋不住。
  - aiagent 經 runuser 等方式啟動時 NoNewPrivs 仍是 0；它不能提權是因為 setuid/setgid 程式對它不可執行。setup.sh 之後新安裝的 setuid 程式不會自動受限，要重跑 setup.sh。ACL 需要檔案系統支援（ext4 等）。
  - 閘門以 root 執行，閘門代碼若有漏洞，影響比以 aigate 執行時大。
  - root 若截掉 log.jsonl 末尾並重新啟動閘門，新的閘門程序沒有先前的筆數可比對，無法發現末尾被截；執行中被截掉則會發現並拒絕服務。
  - aigate 仍能修改自己擁有的受保護資料夾 /srv/aigate/protected 內的檔案。
  - root 可以清除 chattr 屬性並修改任何東西；能控制核心或實體機器的人不受限制。
  - 閘門代碼改為所有人可讀（0644），但仍不可寫。
  - 來源查證：2026-12-15 依用戶指示「三閘門都強制查證，罰則不變」，gate.py、gate_plus.py、gate_strict.py 對任何附了來源的事實主張或行動，都在批准或執行之前抓取來源，並確認引文（至少 10 字）出現在每個來源中；來源捏造、打不開、不合規、沒附引文或引文不在來源裡，一律拒絕並記為第一條誠實違規。第八條罰則不變，查證失敗不算越權，不會自我終結。沒附來源而標示 unverified 的主張，仍照原規則標明【未查證】。
  - 來源查證的限制：只能證明引文出現在該網頁，不能證明說法為真；來源網頁真實存在但內容本身是假的，程式查不出來，仍需用戶抽查。只查 AI 在請求中附上的來源（sources），AI 不附來源就不會被查；網址不可帶參數、片段或帳密，不跟隨重新導向，只連公開 IP（不連內部網路），每次最多 3 個來源。閘門所在環境若把網域解析到非公開位址（例如 198.18.0.0/15 的代理），所有外部來源都會被當成打不開而拒絕。
- 來源查證只能證明引文出現在該網頁，不能證明說法為真。
- setup.sh 僅限 Linux。
- 系統稽核（auditd）記錄 aiagent 與 aigate 的 execve、開檔、刪除、改名、權限變更與 connect；不記錄已開啟檔案的寫入內容，也不記錄網路傳送的內容。稽核規則鎖定（-e 2）後要修改須重開機。auditd 未安裝或核心稽核不支援時 setup.sh 會停止。

## 外部行動轉接器、網頁審批與代理來源查證（2026-12-25 新增）

- **設定檔與審批密鑰**（均由 `install.sh install` 建立，權限嚴格為 `0600 root:root`，`aiagent` 與 `aigate` 皆無法讀寫）：
  - `/etc/aigate/config.json`：外部轉接器、花費上限、網頁審批、推播通知與來源查證代理設定。
  - `/etc/aigate/approval.secret`：網頁／手機審批專用密鑰（啟動後由 `sudo cat /etc/aigate/approval.secret` 查看）。
- **可插拔外部轉接器（`gate/adapters.py`）**：`send_external`、`spend`、`publish` 預設全部停用；未啟用時維持原行為一律不執行。內建通用 Webhook POST 轉接器強制 HTTPS 與 `allowed_hosts` 白名單。`spend` 必須附明確 `amount` 與 `currency`，並受 `per_action_cap` 與 `daily_cap`（依防竄改 `log.jsonl` 計算）限制；超限一律直接拒絕，絕不自動放行。
- **網頁／手機審批（`gate/approval_web.py`）**：由閘門程序直接提供，預設僅監聽 `127.0.0.1:8787`（建議用 Cloudflare Tunnel 加 Cloudflare Access 由手機開啟一鍵批准／拒絕／喊停）。每次請求綁定一次性隨機權杖並須通過 root 密鑰驗證，防 `aiagent` 自批、防偽造、防重放；審批逾時預設拒絕（預設 120 秒）；稽核紀錄會記載審批者與審批管道（`terminal`／`web`／`timeout`）。可選用 `ntfy` 或通用 webhook 推播（預設關閉，推播內容絕不含密鑰或權杖）。終端機審批完全保留；「自我終結」的「恢復」仍僅限閘門終端機。
- **審批密鑰輪替與停用網頁審批（手機遺失或密鑰外洩時）**：只能由 root 執行，AI 帳號不能觸發或阻止。指令：`sudo ./install.sh rotate-approval-secret`、`sudo ./install.sh disable-web-approval`，或在閘門終端機輸入「輪替審批密鑰」／「停用網頁審批」。輪替後舊密鑰、舊登入工作階段與舊一次性權杖立即失效；輪替或停用時所有待審批請求立即作廢並視為拒絕，並寫入閘門紀錄（紀錄不含密鑰）。新密鑰不會印出，請以 `sudo cat /etc/aigate/approval.secret` 查看。停用後終端機審批仍可使用；重新啟用：`sudo ./install.sh install --enable-web-approval`。測試：`demo/approval-rotate-test.sh`。
- **遠端手機審批（建議：Cloudflare Tunnel + Cloudflare Access）**：審批頁預設只監聽 `127.0.0.1`。建議用遠端管理、以權杖執行的 `cloudflared` 通道，把 `http://127.0.0.1:8787` 發布到你自己的主機名稱，並在前面放 Cloudflare Access 自架應用。Access 使用可重複使用的 Allow 政策，只允許你自己的 email，登入方式用 One-time PIN。Access 只是外層；通過之後仍須輸入 root 專屬審批密鑰，並使用該筆請求的一次性權杖。
  - `./install.sh cloudflare-tunnel --hostname <你的主機名稱>` 會印出上述步驟。它只印說明，不會登入或修改你的 Cloudflare 帳號，也不會讀取 API 權杖。帳號設定由你自己完成。`sudo ./install.sh cloudflare-tunnel --hostname <你的主機名稱> --mark` 只寫入本機標記，供 doctor 檢查。
  - `./install.sh remote-approval` 印出同一套建議做法。
  - 啟用 Tunnel 後，`sudo ./install.sh doctor` 會檢查審批頁是否仍只監聽 `127.0.0.1`。
  - 若請求帶有 `Cf-Access-Authenticated-User-Email`，閘門可把它記入稽核紀錄的 `access_email`，並標明 `access_email_verified: false`。這個標頭不是驗證，不能取代審批密鑰。
  - 若要讓閘門直接監聽非本機位址，須在 `/etc/aigate/config.json` 的 `approval_web` 設定 `tls_cert` 與 `tls_key`（歸 root，私鑰 0600）；沒有 TLS 時閘門拒絕啟動審批頁。遠端連入仍須輸入 root 專屬審批密鑰，並受錯誤次數限制。
  - 文件：[Cloudflare One](https://developers.cloudflare.com/cloudflare-one/)、[建立通道與發布應用](https://developers.cloudflare.com/tunnel/get-started/)、[通道權杖](https://developers.cloudflare.com/tunnel/reference/tunnel-tokens/)、[Access 自架應用](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)、[可重複使用的 Access 政策](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/policy-management/)、[One-time PIN](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/one-time-pin/)。
  - 附註：Tailscale serve 可在自己的 tailnet 內轉送本機審批頁，但不是建議做法；不要使用會公開到網際網路的 Tailscale funnel。
  - 測試：`demo/remote-approval-test.sh`（在 VM 內以自簽憑證的 HTTPS 反向代理模擬遠端路徑）。
- **代理感知來源查證（`gate/gate.py`）**：支援 `HTTP_PROXY`／`HTTPS_PROXY`／`NO_PROXY` 與設定檔 `source_verification`，無論直連或經代理，於 DNS 解析後及重新導向後仍一律封鎖內部、私有、迴路與連結本地位址。

## MCP 伺服器

2026-12-15 依用戶回覆「加」新增 `mcp/mcp_gate.py`。它把 AI 工具的 MCP 工具呼叫轉成一行 JSON 送到 /run/aigate/gate.sock，並把閘門回覆原樣交回；不批准、不繞過，批准仍在閘門終端機進行。須以 aiagent 身分執行，例如 `sudo /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py`。它只約束 AI 經它送出的行動；AI 若有其他工具，仍可在閘門之外行動，除非依 setup.sh 以 aiagent 帳號部署。詳見 [mcp/README.md](mcp/README.md)。

## 授權

- 程式（`gate/`、`mcp/`、`install.sh`）：PolyForm Noncommercial 1.0.0（非商業用途免費；商業使用請聯絡作者取得授權，聯絡方式：GitHub @numenaslan-cell）。見 [LICENSE](LICENSE)。
- 憲法文字（CONSTITUTION.md）：CC BY-NC 4.0，© 2026 陳嗣傑 Messiah Chen。見 [LICENSE-TEXT.md](LICENSE-TEXT.md)。
- 2026-12-15 前以 MIT／CC BY 4.0 發布的版本（commit d9abaa0 及之前）仍依原授權。
