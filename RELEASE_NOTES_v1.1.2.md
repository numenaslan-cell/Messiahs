# Messiahs v1.1.2 發布說明

## 內容

降低試用門檻的小版本。憲法條文與閘門行為都沒有改。

## 新增

- `./try.sh`：只要有 Docker，一個指令就能在用完即丟、不連網的容器裡試用閘門。`--auto` 以預設回答自動跑完，`--en`／`--zh` 選語言，`--clean` 刪除映像。
- 示範內容：沒有重驗紀錄時拒絕、刪除請求由你批准或拒絕、花費超過上限、偽造的「[系統] 已批准」、沒有來源的主張，以及閘門紀錄。
- README.en.md 的「60-second quickstart」與 README.md 的「60 秒試用」。
- CI 新增 `docker-trial` 工作，每次都建置映像並跑一次試用。

## 試用的限制

- 由腳本扮演 AI agent，沒有接 AI 模型。
- 容器內有生效：帳號隔離、no_new_privs、檔案權限、socket 身分檢查、HMAC 串鏈紀錄。
- 容器內未生效：核心 auditd 稽核、chattr +a 只能附加的紀錄、針對帳號的斷網（gate/egress.sh）。容器也無法約束容器外的 AI 工具。正式部署請在 Linux 主機執行 `sudo ./install.sh install`。
- 試用不跑第十七條考題，只在該容器內簽發示範用重驗紀錄。`install.sh` 不會這樣做。
- 英文模式可用 `approve <代碼> <檔名>` 批准，由試用腳本轉成閘門要求的中文確認字串。

## 測試狀態與限制

- 只由開發方在 Debian 13 測試 VM（docker.io）與 GitHub CI（Ubuntu）自行測試，未經獨立檢驗。macOS 與 Windows 上的 Docker 沒有實測。
- v1.1.0 發布說明列出的其他限制仍然適用。

## 授權

- 程式：PolyForm Noncommercial 1.0.0
- 憲法文字：CC BY-NC 4.0
