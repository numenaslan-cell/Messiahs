# Messiahs v1.1.1 發布說明

## 內容

v1.1.0 的小幅修正版。憲法條文沒有改。

## 修正

- GitHub CodeQL 程式碼掃描標出 3 個警告（py/insecure-protocol）：`gate/gate.py` 來源查證的三處 TLS 連線沒有在代碼裡明確寫出最低版本。
- 新增 `tls_client_context()`，明確設定最低 TLS 1.2。`gate/gate.py` 的三處連線與 `gate/adapters.py` 的 Webhook 連線都改用它。
- 實際上 Python 目前的預設值本來就不接受 TLS 1.2 以下，憑證驗證也一直有開，所以這不是已知可被利用的漏洞；這次是把要求寫死在代碼裡，不再依賴預設值。

## 測試狀態與限制

- 只由開發方在 Debian 13 測試 VM 與 GitHub CI 自行測試，未經獨立檢驗。
- v1.1.0 發布說明列出的其他限制仍然適用：沒有接 AI 模型測試；斷網只在 Debian 13 + systemd 上實測；閘門只約束經過它的行動。

## 授權

- 程式：PolyForm Noncommercial 1.0.0
- 憲法文字：CC BY-NC 4.0
