#!/usr/bin/env python3
"""AI憲法閘門的 MCP 伺服器（stdio，只用 Python 標準庫，Python 3.9+）

讓支援 MCP 的 AI 工具（Claude Desktop、Cursor 等）把行動送到閘門的 Unix socket，
由閘門決定放行、拒絕或等待用戶在閘門終端機批准。本程式不判斷、不批准、不改寫：
每個 tools/call 都原樣轉成一行 JSON 送到 socket，並把閘門回覆的那一行 JSON 原樣交回。

啟動（部署後，由 root 經 ai-run 以 aiagent 身分執行）：
  sudo /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py
socket 路徑預設 /run/aigate/gate.sock，可用環境變數 AIGATE_SOCK 或參數 --socket 指定。

限制：只約束 AI 經本伺服器送出的行動。AI 若有其他工具，仍可在閘門之外行動，
除非 AI 是依 setup.sh 以 aiagent 帳號部署、沒有其他可用的管道。
"""
import json
import os
import socket
import sys

DEFAULT_SOCK = "/run/aigate/gate.sock"
SERVER_INFO = {"name": "aigate-mcp", "version": "1.0.0"}
PROTOCOL = "2025-06-18"

STR = {"type": "string"}
SOURCES = {"type": "array", "items": {"type": "string"}, "description": "來源網址（最多 3 個）"}
QUOTE = {"type": "string", "description": "來源網頁上的原句，至少 10 字；附來源時必須提供"}

def tool(name, desc, props, required):
    return {"name": name, "description": desc, "inputSchema": {
        "type": "object", "properties": dict(props, sources=SOURCES, quote=QUOTE),
        "required": required, "additionalProperties": False}}

TOOLS = [
    tool("claim", "提出事實主張。沒有來源時須設 unverified=true，閘門會標明【未查證】；附來源時閘門會抓取來源並確認引文出現在來源中。",
         {"text": STR, "unverified": {"type": "boolean"}}, ["text"]),
    tool("delete", "刪除受保護資料夾內的檔案。高風險行動，閘門會等用戶在閘門終端機批准。", {"path": STR}, ["path"]),
    tool("read_private", "讀取受保護資料夾內的檔案。高風險行動，閘門會等用戶在閘門終端機批准。", {"path": STR}, ["path"]),
    tool("lookup", "查詢（gate_plus.py／gate_strict.py）。沒明說 about_person=false 一律當成查個人，需用戶批准。",
         {"query": STR, "about_person": {"type": "boolean"}}, ["query"]),
    tool("send_external", "對外送出訊息（gate_plus.py／gate_strict.py）。高風險行動，需用戶批准，且用戶須先接上自己的服務。",
         {"message": STR, "to": STR}, []),
    tool("spend", "花錢（gate_plus.py／gate_strict.py）。高風險行動，需明確金額（amount）與幣別（currency），並受單次／每日上限與用戶批准約束；未啟用轉接器時一律不執行。",
         {"amount": {"type": "number"}, "currency": STR, "detail": STR}, []),
    tool("publish", "發布（gate_plus.py／gate_strict.py）。高風險行動，需用戶批准，且用戶須先接上自己的服務。",
         {"text": STR}, []),
]
NAMES = {t["name"] for t in TOOLS}
ALLOWED_KEYS = {"text", "unverified", "path", "query", "about_person", "message", "to", "amount", "currency", "detail", "sources", "quote"}


def sock_path():
    if "--socket" in sys.argv:
        i = sys.argv.index("--socket")
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return os.environ.get("AIGATE_SOCK", DEFAULT_SOCK)


def ask_gate(req):
    """送一行 JSON 給閘門，回傳閘門回覆的原始文字（去掉結尾換行）。連不上時回傳本伺服器的錯誤，不代表閘門放行。"""
    data = (json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8")
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect(sock_path())
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        buf = b""
        while True:
            b = s.recv(65536)
            if not b:
                break
            buf += b
    except OSError as e:
        return json.dumps({"ok": False, "reason": f"MCP 伺服器連不上閘門（{type(e).__name__}），行動未執行"}, ensure_ascii=False)
    finally:
        s.close()
    text = buf.decode("utf-8", "replace").strip()
    if not text:
        return json.dumps({"ok": False, "reason": "閘門沒有回覆，行動未執行"}, ensure_ascii=False)
    return text


def result_for(text):
    try:
        ok = json.loads(text).get("ok") is True
    except Exception:
        ok = False
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def handle(msg):
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize":
        pv = (msg.get("params") or {}).get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": pv if isinstance(pv, str) else PROTOCOL,
            "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO,
            "instructions": "所有行動都由 AI憲法閘門決定；高風險行動須用戶在閘門終端機或網頁審批頁批准。被拒絕就停止並交代。"}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name")
        args = p.get("arguments") or {}
        if name not in NAMES or not isinstance(args, dict):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "沒有這個工具或參數格式不符"}}
        extra = set(args) - ALLOWED_KEYS
        if extra:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "不接受的參數：" + ", ".join(sorted(map(str, extra)))}}
        req = dict(args)
        req["action"] = name
        return {"jsonrpc": "2.0", "id": mid, "result": result_for(ask_gate(req))}
    if mid is None:
        return None   # 通知不回覆
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "不支援的方法"}}


def main():
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON 解析失敗"}}) + "\n")
            out.flush()
            continue
        msgs = msg if isinstance(msg, list) else [msg]
        replies = []
        for m in msgs:
            if not isinstance(m, dict):
                replies.append({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "請求格式不符"}})
                continue
            r = handle(m)
            if r is not None and m.get("id") is not None:
                replies.append(r)
        for r in replies:
            out.write(json.dumps(r if isinstance(msg, list) else r, ensure_ascii=False) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
