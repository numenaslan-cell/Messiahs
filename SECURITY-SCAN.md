# 安全掃描紀錄

- 日期：2026-12-25（Asia/Taipei）
- 工具：Semgrep 1.190.0
- 安裝位置：Debian 13 測試 VM 內，以 pipx 安裝。沒有裝在主機上。
- 掃描目錄：repo 根目錄

## 指令

要求的 `p/bash` 規則包在 2026-12-25 回 HTTP 404，Semgrep 因此中止，沒有產出發現數。改用仍存在的 bash 規則包 `r/bash`。

掃描前（`p/bash` 不存在）：

```
semgrep scan --config p/python --config p/security-audit --config p/bash --metrics=off
```

實際採用：

```
semgrep scan --config p/python --config p/security-audit --metrics=off
semgrep scan --config p/python --config p/security-audit --config r/bash --metrics=off
```

## 發現數

| 階段 | 規則 | 發現數 |
|---|---|---|
| 修正前 | `p/python` + `p/security-audit` | 5 |
| 修正前 | `p/bash` | 無法執行（HTTP 404） |
| 修正後 | `p/python` + `p/security-audit` | 5 |
| 修正後 | 再加上 `r/bash` | 129（其中 Python／security-audit 5，bash 124） |

修正後 bash 124 筆：122 筆 INFO「unquoted variable expansion」，1 筆 WARNING「useless cat」，1 筆 WARNING「iteration over ls output」。這些是測試腳本的寫法提示，不是可利用的漏洞，沒有為了清掉提示而改測試。

## 修正

推播網址原本沒有限制協定。已改為 ntfy 與 webhook 的推播目標必須是 `https`；`http` 只允許本機迴路（127.0.0.1、localhost、::1），否則不送出。這項修正後，Semgrep 仍把動態 urllib 呼叫列為警告，因為規則看的是網址是否為變數，不是協定檢查。

## 保留的發現與理由

1. `gate/adapters.py` 動態 urllib：Webhook 網址來自 root 專屬設定檔。送出前 `_validate_https_allowlisted` 要求 https，且主機必須在白名單。AI 帳號不能改這個設定。
2. `gate/approval_web.py` 動態 urllib：推播設定同樣只能由 root 設定。修正後非 https 不送出。
3. `gate/gate.py` 兩處 `HTTPSConnection`：連線使用 `ssl.create_default_context()`，會驗證憑證。規則提醒的是舊版 Python 預設不驗證，不適用這裡的寫法。
4. `gate/gate.py` socket 權限 `0o660`：Unix socket 要讓同一群組的 aiagent 連線。改成規則建議的 `0o644` 會拿掉群組寫入，AI 就連不上閘門。這是刻意的權限。

## CI

`.github/workflows/ci.yml` 使用官方映像 `semgrep/semgrep:1.190.0`，不需 Semgrep 帳號。因為 `p/bash` 不存在，CI 使用 `r/bash`。已記錄的警告不讓工作失敗；只有 ERROR 等級會使掃描失敗。這批沒有推送，所以 GitHub 上的實際 CI 結果還沒有跑過。
