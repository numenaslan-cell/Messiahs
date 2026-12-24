# Messiahs v1.0.0 發布說明（草稿，待作者確認）

這是草稿，尚未建立 GitHub Release，標籤 v1.0.0 只在本機，沒有推送。

## 內容

AI憲法（2026-12-25 版，第一條至第十六條、附則六位元狀態規則）與作業系統層強制隔離的 AI 高風險行動閘門。

## 這一版的主要內容

- 一鍵安裝與管理：`install.sh`（install、doctor、mcp-config、uninstall、rotate-approval-secret、disable-web-approval、remote-approval、verify-checksums）。
- MCP 伺服器 `mcp/mcp_gate.py`，可接 Claude Desktop、Cursor 等工具。
- 可插拔外部行動轉接器：`send_external`、`spend`、`publish` 預設停用，只能由 root 專屬設定檔啟用；`spend` 受單次與每日上限約束。
- 網頁／手機審批：root 專屬密鑰與每筆一次性權杖，逾時預設拒絕；建議用 Cloudflare Tunnel 加 Cloudflare Access 從手機連入；Access 不能取代 root 專屬審批密鑰。支援 TLS。
- 審批密鑰輪替與停用網頁審批：手機遺失或密鑰外洩時使用，待審批請求作廢並視為拒絕。
- 代理感知來源查證，並封鎖私有、迴路與連結本地位址。
- 憲法附錄改為 SHA-256 表格，附核對腳本。
- GitHub Actions CI，含不需帳號的 Semgrep 掃描。
- Docker 試用映像固定基礎映像 digest，並附 `.dockerignore`。

## 授權

- 程式：PolyForm Noncommercial 1.0.0
- 憲法文字：CC BY-NC 4.0

## 限制

- 正式部署僅支援 Linux；Docker 只供試用，沒有主機層級的系統稽核與只能附加紀錄保護。
- 若用戶自己以 root 啟動 AI，帳號隔離擋不住。
