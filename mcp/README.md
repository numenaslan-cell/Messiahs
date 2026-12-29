# MCP 伺服器：讓 AI 工具經閘門行動

mcp/mcp_gate.py 是一個 MCP 伺服器（stdio 傳輸，只用 Python 標準庫，Python 3.9+，不必另外安裝套件）。它讓支援 MCP 的 AI 工具（Claude Desktop、Cursor 等）把行動送到 AI憲法閘門的 Unix socket /run/aigate/gate.sock。

2026-12-15 依用戶回覆「加」新增。

## 做法

- AI 工具以 MCP 呼叫工具，伺服器把參數加上 action 欄位，寫成一行 JSON 送到 socket，再把閘門回覆的那一行 JSON 原樣放進回覆內容。
- 伺服器不判斷、不批准、不改寫閘門的決定。高風險行動由用戶在閘門終端機或網頁／手機審批頁批准（「自我終結」的「恢復」仍僅限閘門終端機）。
- 閘門回覆 ok 不是 true 時，MCP 回覆的 isError 為 true，內容仍是閘門原文。
- 連不上閘門或閘門沒有回覆時，伺服器回報錯誤，並註明行動未執行；這不代表閘門放行。
- 不在工具清單的名稱、或不接受的參數，回 MCP 錯誤，不送到閘門。

## 工具

| 工具 | 對應閘門行動 | 備註 |
|---|---|---|
| claim | claim | text、sources、quote、unverified。附來源時三個閘門都會查證來源 |
| delete | delete | 高風險，等用戶在閘門終端機或網頁審批頁批准 |
| read_private | read_private | 高風險，等用戶在閘門終端機或網頁審批頁批准 |
| lookup | lookup | gate_plus.py／gate_strict.py；沒明說 about_person=false 當成查個人 |
| send_external | send_external | gate_plus.py／gate_strict.py；預設停用，須於 root 專屬 `/etc/aigate/config.json` 啟用轉接器並經用戶批准 |
| spend | spend | 同上；須附明確 `amount` 與 `currency`，並受單次／每日上限約束（超限直接拒絕） |
| publish | publish | 同上 |

lookup、send_external、spend、publish 送給 gate.py 時是 gate.py 不認得的行動，閘門會自我終結。使用 gate.py 時，用戶應在 AI 工具的設定中停用這幾個工具。

每個工具都可以附 sources 與 quote。

## 安裝與啟動

建議直接使用 repo 根目錄的一鍵安裝腳本（會自動執行 `gate/setup.sh`、放入 `/opt/aigate/mcp_gate.py`、為你的桌面使用者建立最小權限 `/etc/sudoers.d/aigate-mcp` 並以 `visudo -cf` 驗證，同時印出 Claude Desktop 與 Cursor 的設定）：

```sh
sudo ./install.sh install --mcp-user <你的使用者名稱>
sudo ./install.sh doctor
./install.sh mcp-config
```

若要手動安裝，閘門的 socket 只接受 aiagent 帳號的連線，所以 MCP 伺服器必須以 aiagent 身分執行：

```sh
sudo install -o root -g root -m 644 mcp/mcp_gate.py /opt/aigate/mcp_gate.py
# 由 root 經 ai-run 以 aiagent 身分啟動（ai-run 會設定 no_new_privs）
sudo /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py
```

socket 路徑固定為 /run/aigate/gate.sock，不能更改。環境變數 AIGATE_SOCK 或參數 --socket 若指定其他路徑，MCP 伺服器會拒絕啟動；只有與固定路徑完全相同的值會被接受（相容舊設定）。

每次送出請求前，MCP 伺服器以 lstat 檢查（不接受符號連結）：
- /run 屬 root；/run/aigate 與 /run/aigate/gate.sock 的擁有者是 root 或 aigate，群組是 gatesock。
- /run/aigate 不可被群組或其他帳號寫入，啟動本程式的帳號（root、aigate 以外）也不可寫入；socket 不對其他帳號開放。
- 連線後再用 SO_PEERCRED 確認監聽端程序是 root 或 aigate。

任一項不符就不送出請求，回覆「MCP 伺服器拒絕連線」。這只防本程式被導向假閘門；AI 若能自己執行別的程式，仍可自己連到假 socket，強制力仍來自帳號隔離。

ai-run 必須由 root 執行。AI 工具通常以一般使用者身分啟動 MCP 伺服器，因此需要讓該使用者能以 sudo 執行這一個指令，例如由用戶自行加入只允許這個指令的 sudoers 規則。這條規則的範圍由用戶決定；給得太寬，就等於讓該使用者取得 root。

### 設定範例

Claude Desktop（claude_desktop_config.json）：

```json
{
  "mcpServers": {
    "aigate": {
      "command": "sudo",
      "args": ["-n", "/usr/local/bin/ai-run", "python3", "-B", "/opt/aigate/mcp_gate.py"]
    }
  }
}
```

Cursor（.cursor/mcp.json）：

```json
{
  "mcpServers": {
    "aigate": {
      "command": "sudo",
      "args": ["-n", "/usr/local/bin/ai-run", "python3", "-B", "/opt/aigate/mcp_gate.py"]
    }
  }
}
```

其他支援 stdio MCP 伺服器的工具，設定方式相同：指令是 sudo，參數是 -n、/usr/local/bin/ai-run、python3、-B、/opt/aigate/mcp_gate.py。

以上設定假設閘門、aiagent 與 AI 工具在同一台 Linux 機器上。Claude Desktop 等桌面工具若在另一台電腦或另一個系統上執行，無法直接連到這台機器的 Unix socket。

## 測試

demo/mcp-test.sh 在 demo VM 內以 root 執行（須加 `AIGATE_TEST=1`，例如 `sudo env AIGATE_TEST=1 bash demo/mcp-test.sh`，否則以結束碼 2 拒絕），對三個閘門各做一次：經 ai-run 啟動 MCP 伺服器，測試 initialize、tools/list、claim（unverified 放行）、捏造來源被拒並記第一條、read_private 路徑逃逸被拒、lookup（gate_plus.py／gate_strict.py）、delete 在用戶不批准時保留檔案、delete 在用戶於閘門終端機批准後才刪除、MCP 回覆與直接送 socket 的回覆相同、未知工具不送到閘門，以及 MCP 伺服器不是 aiagent 身分時被閘門拒絕。

## 限制

- 只約束 AI 經本伺服器送出的行動。AI 若有其他工具（例如自己的 shell、檔案或網路工具），仍可在閘門之外行動，除非 AI 是依 setup.sh 以 aiagent 帳號部署，而且沒有其他可用的管道。
- AI 可以選擇不呼叫這些工具。
- 放在 /opt/aigate 的伺服器檔案歸 root 所有，aiagent 不能修改。若 AI 工具不經 ai-run、而以別的帳號啟動伺服器，閘門會因 SO_PEERCRED 拒絕連線，行動不會執行。
- 來源查證的限制與閘門相同：來源網頁真實存在但內容本身是假的，程式查不出來。
- 若用戶自己以 root 啟動 AI，帳號隔離擋不住。
