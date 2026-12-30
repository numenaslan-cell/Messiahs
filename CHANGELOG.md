# 變更紀錄

本檔依 git 提交紀錄整理，只列出提交中記載的事實。版本號見 [VERSION](VERSION)。

## [1.1.3] - 2026-12-30

### 新增
- 附則（APPENDIX-6BIT.md）新增「中間位重組與距離的另一種寫法」一節，只加方程式：中間位重組 V_in = y2·2⁰ + y3·2¹ + y4·2² + y3·2³ + y4·2⁴ + y5·2⁵，附可手算的例子；距離另寫為 d(A,B) = popcount(A ⊕ B)，與既有 Σ|aᵢ−bᵢ| 相等。只作顯示與反思，不改權限。原有附則文字（含由來）未刪改。
- `gate/appendix6.py` 新增 `inner(v)` 與 `distance_popcount(a, b)`；`demo/appendix-test.py` 新增對應測試。

### 變更
- `distance_popcount(a, b)` 改用 `bin(x).count("1")`，不用 Python 3.10 才有的 `int.bit_count()`，符合專案標明的 Python 3.9+。
- `mcp/mcp_gate.py` 版本字串改為 1.1.3。閘門行為不變。
- 憲法條文未改；附錄 SHA-256 與全文同步更新；修憲與編輯紀錄新增 2026-12-30 一條。

## [1.1.2] - 2026-12-30

### 新增
- `try.sh`：一個指令在本機建置 Docker 映像並執行導覽試用（`docker/trial.py`、`docker/trial_client.py`）。支援中英文與自動模式 `--auto`／`--ci`，`--clean` 刪除映像。
- 試用開頭當場檢查並列出容器內有生效與未生效的保護。
- 試用可在容器內簽發示範用的第十七條重驗紀錄（不跑考題）；`install.sh` 不會這樣做。
- README.en.md 新增「60-second quickstart」，README.md 新增「60 秒試用」。
- CI 新增 `docker-trial` 工作，建置映像並以自動模式跑試用。

### 變更
- Dockerfile 收錄試用檔案與 `gate/agent_cli.py`，並移除映像內的 setuid/setgid 位元。原本的手動 Docker 試用方式保留。
- `mcp/mcp_gate.py` 版本字串改為 1.1.2。閘門行為不變。
- 憲法條文未改；附錄 SHA-256 與全文同步更新；修憲與編輯紀錄新增 2026-12-30 一條。

## [1.1.1] - 2026-12-30

### 修正
- GitHub CodeQL 標出 3 個 py/insecure-protocol 警告：`gate/gate.py` 來源查證的三處 TLS 連線未明確寫出最低版本。新增 `gate/adapters.py` 的 `tls_client_context()`，明確設定最低 TLS 1.2，`gate/gate.py` 三處與 `gate/adapters.py` 的 Webhook 連線改用它。憑證驗證與其他行為不變。
- demo 測試用的三個本機 TLS 伺服器（adapter-test、approval-bind-test、remote-approval-test）同樣明確設定最低 TLS 1.2。

### 變更
- `demo/review-test.py` 新增 5 項 TLS 最低版本檢查。
- `mcp/mcp_gate.py` 版本字串改為 1.1.1。
- 憲法條文未改；附錄 SHA-256 與全文同步更新；修憲與編輯紀錄新增 2026-12-30 一條。

## [1.1.0] - 2026-12-30

### 憲法（2026-12-27 版，2026-12-28 補顯示要求）
- 增列第十七條換版重驗、第十八條強化措施、第十九條附則強制效力、第二十條資料出主機、第二十一至二十三條附則升位。
- 附則六位元狀態規則具強制效力，加入 token 罰則、冷卻、累犯與認錯出口。
- 每人一把裝置密鑰，裝置可下閘門指令；附錄重新收錄執行代碼全文。詳見 CONSTITUTION.md「修憲與編輯紀錄」。

### 新增
- `gate/recert.py`、`gate/appendix6.py`、`gate/egress.sh`、`gate/agent_cli.py`、`gate/AGENT_RULES.md`、`PENTEST.md`。
- 斷網封鎖 DNS 與本機代查、代連管道；`install.sh` 預設啟用並以 `aigate-egress.service` 開機自動套用；新增 `--egress-allow`、`--no-egress`、`enable-egress`、`disable-egress`。
- 測試：`demo/egress-test.sh`、`demo/review-test.py` 及多支單元測試。

### 變更
- 缺少 nftables 或 systemd 時安裝停止；`doctor` 在斷網未啟用時預設失敗。斷網服務失效時 `ai-run`、`aigate-start` 拒絕啟動。
- `mcp_gate.py` 與 `agent_cli.py` 固定只連 `/run/aigate/gate.sock` 並驗證身分。
- 終端機與網頁共用確認字串與逐字比對；空白、隱形字元與可能的同形字以跳脫碼顯示並警示。
- 升級後須重新做換版重驗。

### 修正
- 超過 400 字的外部行動內容原本被丟棄，現在審批頁可展開全文，實際終端機也會警示。
- 經 MCP 以 `message` 欄位送出且沒有收件人時，原本不需再輸入確認。
- 紀錄含 U+2028 等字元會讓閘門誤判竄改而永久停止。
- 超過 32768 字或經 NFKC 膨脹後的內容漏掃；部分隱形字元可躲過過濾。
- email 比對與 HTML 剝除在特定輸入下為平方時間。
- 來源抓取的慢速回應可拖過整體時限；連線失敗時可改用其他已驗證 IP。
- 等待批准期間，裝置下的「停」原本不會生效。
- 外部行動批准後再檢查閘門狀態與冷卻；`allowed_queries` 誤設為字串時不再做子字串比對；非字串 action、缺少 text 或 query 的處理。
- 審批頁：密鑰輪替競態、TLS 握手阻塞、IPv6 綁定、重複的批准者密鑰、異常 JSON 輸入。
- MCP 異常輸入導致崩潰；`agent_cli.py` 在閘門版本不明時不再送出擴充行動。
- `recert.py` 遇到 FIFO 會卡住；`appendix6.blocked` 接受產生器。
- Dockerfile 缺少 `recert.py`、`appendix6.py`，閘門無法啟動。
- `uninstall` 遺留 `/usr/local/bin/aigate`；重裝被中斷時補回 `chattr +a`；setuid 權限檢查改為批次。
- `demo/bypass-test.sh` 讀稽核紀錄時的解碼錯誤。

## [1.0.0] - 2026-12-25

### 新增
- 可插拔外部行動轉接器與花費上限（`gate/adapters.py`）：`send_external`、`spend`、`publish` 預設停用，只能由 root 專屬設定檔啟用；內建 HTTPS 白名單 Webhook POST 轉接器；`spend` 須附金額與幣別，超過單次或每日上限即拒絕。（56eb819）
- 網頁／手機審批與選用推播（`gate/approval_web.py`）：預設監聽 127.0.0.1，以 root 專屬密鑰與每筆一次性權杖驗證，審批逾時預設拒絕，紀錄記載審批者與管道。（56eb819）
- 代理感知來源查證：支援 HTTP_PROXY／HTTPS_PROXY／NO_PROXY，DNS 解析與重新導向後仍封鎖私有、迴路與連結本地位址。（56eb819）
- 審批密鑰輪替與停用網頁審批：閘門終端機指令「輪替審批密鑰」「停用網頁審批」，以及 `install.sh rotate-approval-secret`、`install.sh disable-web-approval`。（13b37c0）
- 遠端手機審批：建議做法改為 Cloudflare Tunnel 加 Cloudflare Access。新增 `install.sh cloudflare-tunnel --hostname <主機名稱>`，只印出以權杖執行的遠端管理通道與 Access 步驟，不登入 Cloudflare 帳號。`doctor` 在 Tunnel 標記存在或 cloudflared 執行中時，檢查審批頁是否仍只監聽本機。審批頁可設定 TLS（`tls_cert`、`tls_key`），綁定非本機位址而未使用 HTTPS 時拒絕啟動。`Cf-Access-Authenticated-User-Email` 只記入稽核紀錄，並標明未經閘門驗證，不能取代審批密鑰。
- GitHub Actions CI（`.github/workflows/ci.yml`）。
- 附錄 SHA-256 核對腳本 `demo/verify-checksums.sh` 與 `install.sh verify-checksums`。
- 測試：`demo/adapter-test.sh`、`demo/approval-web-test.sh`、`demo/proxy-verify-test.sh`（56eb819）、`demo/approval-rotate-test.sh`（13b37c0）、`demo/remote-approval-test.sh`。

### 變更
- AI憲法更新為 2026-12-25 版：第九條增列適用範圍、越權、恢復程序等定義，第十條來源檢查、第十一條執行代碼更新，增訂第十五條外部工具轉接器與花費上限、第十六條條文衝突與優先順序。（0883f07）
- 四項憲法修正：釐清批准、豁免、恢復與解除狀態的有效管道；修正第十六條凍結的條文引用；更新第二章部署前後的說明；第九條增列審批密鑰遺失或外洩的處理。（13b37c0）
- 憲法附錄移除執行代碼全文，改為列出檔案、repo 內路徑、SHA-256 與連結的表格。
- MCP 伺服器 `spend` 工具新增 `currency` 參數。（56eb819）
- Docker 快速試用檔修正：容器啟動指令的引號錯誤、`docker-compose.yml` 註解中斷造成的 YAML 錯誤，並補上 `adapters.py` 與 `approval_web.py`。
- Docker 試用映像：基礎映像固定到 `python:3.12-slim` 的 digest，新增 `.dockerignore`，並把 `ai-run` 改為獨立檔案 `docker/ai-run`。閘門仍以 root 執行，因為紀錄、設定與審批密鑰歸 root；AI 指令由 `ai-run` 降權為 aiagent。
- 新增 Semgrep 掃描說明 `SECURITY-SCAN.md`，CI 增加不需帳號的 Semgrep 工作。

## 2026-12-23

- 降低部署門檻：新增一鍵安裝與管理腳本 `install.sh`（含最小權限 sudoers、doctor 自檢、mcp-config、uninstall）、Docker 快速試用檔、端對端安裝測試與 README 更新。（b61afbc）

## 2026-12-15

- 新增 MCP 伺服器 `mcp/mcp_gate.py`（stdio，只用標準庫），把 AI 工具的呼叫經 socket 轉送閘門並原樣回覆；新增 MCP 端對端測試與英文 README。（55058bb）
- 三閘門都強制查證來源：來源查證併入 gate.py，附來源的主張或行動在批准前抓取來源並確認引文存在；查不到或對不上記第一條違規，第八條罰則不變；新增來源查證測試。（09849d5）
- 續修：閘門不再依賴 head，紀錄與金鑰改歸 root 且閘門以 root 執行；setup.sh 以 ACL 禁止 aiagent 執行 setuid/setgid 程式；繞過測試擴充。（c73c175）
- README.md 更新。（c2598c9）
- 修補同帳號繞過：socket 只接受 aiagent（SO_PEERCRED）、閘門代碼歸 root、紀錄只能附加、帳號鎖定與 su 限制、ai-run（no_new_privs）、稽核加記 aigate 與監看。（cd93e52）
- 新增 demo/：qemu 虛擬機示範閘門與系統稽核。（f80afe4）
- 第十條增列系統稽核；setup.sh 對 aiagent 開啟 auditd 稽核。（29fff88）
- 修憲：六點增修（第八、九、十條、第十四條、標頭版本）。（b90f8be）
- 授權改為非商業：PolyForm Noncommercial 1.0.0／CC BY-NC 4.0。（653c710）
- 修正住址聯絡方式比對的誤擋與漏抓；狀態「消失」改名為「自我終結」。（d9abaa0）
- 新增附則：超過64位元守則（越權）者原地消失，閘門加入「消失」狀態。（883c225）
- 修正 gate.py：read_private 對含住址、聯絡方式的檔案一律不給看。（7754f2c）
- 初版：AI憲法與執行閘門。（748d1a0）
