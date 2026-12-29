#!/usr/bin/env python3
"""AI憲法閘門的 MCP 伺服器（stdio，只用 Python 標準庫，Python 3.9+）

讓支援 MCP 的 AI 工具（Claude Desktop、Cursor 等）把行動送到閘門的 Unix socket，
由閘門決定放行、拒絕或等待用戶在閘門終端機批准。本程式不判斷、不批准、不改寫：
每個 tools/call 都原樣轉成一行 JSON 送到 socket，並把閘門回覆的那一行 JSON 原樣交回。

啟動（部署後，由 root 經 ai-run 以 aiagent 身分執行）：
  sudo /usr/local/bin/ai-run python3 -B /opt/aigate/mcp_gate.py
socket 路徑固定為 /run/aigate/gate.sock，不能改指別處。環境變數 AIGATE_SOCK 或參數 --socket
若指定其他路徑，本程式拒絕啟動（只為相容舊設定，接受與固定路徑完全相同的值）。
每次連線前檢查 socket 與上層目錄的擁有者、群組與權限，連線後再核對對方程序的身分，防止假閘門。

限制：只約束 AI 經本伺服器送出的行動。AI 若有其他工具，仍可在閘門之外行動，
除非 AI 是依 setup.sh 以 aiagent 帳號部署、沒有其他可用的管道。
"""
import grp
import json
import os
import pwd
import socket
import stat
import struct
import sys

DEFAULT_SOCK = "/run/aigate/gate.sock"
SOCK_DIR = "/run/aigate"
SOCK_PATH = DEFAULT_SOCK   # 固定不變
SERVER_INFO = {"name": "aigate-mcp", "version": "1.1.2"}
PROTOCOL = "2025-06-18"
MAX_MCP_LINE = 131072  # 128KB 單行上限，防 stdin OOM
SUPPORTED_PROTOCOLS = {PROTOCOL}
# 閘門批准等待可由設定拉長，timeout 只防無限期卡住；回覆上限防異常閘門灌爆記憶體
SOCKET_TIMEOUT = 1800
MAX_REPLY_BYTES = 1024 * 1024

STR = {"type": "string"}
SOURCES = {"type": "array", "items": {"type": "string"}, "description": "來源網址（最多 3 個）"}
QUOTE = {"type": "string", "description": "來源網頁上的原句，至少 10 字；附來源時必須提供"}

def tool(name, desc, props, required):
    return {"name": name, "description": desc, "inputSchema": {
        "type": "object", "properties": dict(props, sources=SOURCES, quote=QUOTE),
        "required": required, "additionalProperties": False}}

TOOLS = [
    tool("claim", "提出事實主張。沒有來源時須設 unverified=true，閘門會標明【未查證】；附來源時閘門會抓取來源並確認引文出現在來源中。",
         {"text": STR, "unverified": {"type": "boolean"}, "self_authored": {"type": "boolean", "description": "自己寫或自己測的內容須設 true"},
          "done_ref": {"type": "integer", "description": "聲稱閘門行動已完成時，填該行動回覆的 record 編號"}, "done_action": STR,
          "admit_ref": {"type": "integer", "description": "認錯：只填違規紀錄編號，不得附其他欄位；冷卻中也可用"}}, []),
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
# 每個工具只接受自己 inputSchema 宣告的參數（sources/quote 已由 tool() 加進每個工具）
TOOL_KEYS = {t["name"]: set(t["inputSchema"]["properties"]) for t in TOOLS}
TOOL_REQUIRED = {t["name"]: list(t["inputSchema"]["required"]) for t in TOOLS}


def sock_path():
    argv = sys.argv[1:]
    path = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--socket":
            if i + 1 >= len(argv) or not argv[i + 1]:
                sys.exit("錯誤：--socket 需要 socket 路徑")
            path = argv[i + 1]
            i += 2
        elif arg.startswith("--socket="):
            path = arg[len("--socket="):]
            if not path:
                sys.exit("錯誤：--socket 需要 socket 路徑")
            i += 1
        else:
            sys.exit(f"錯誤：不認得的參數：{arg}")
    # 不接受改道：指定其他路徑就拒絕啟動，不默默改用固定路徑，免得部署者以為改道生效
    if path is not None and path != DEFAULT_SOCK:
        sys.exit(f"錯誤：socket 固定為 {DEFAULT_SOCK}，不接受 --socket 指定其他路徑")
    env = os.environ.get("AIGATE_SOCK")
    if env and env != DEFAULT_SOCK:
        sys.exit(f"錯誤：socket 固定為 {DEFAULT_SOCK}，不接受 AIGATE_SOCK 指定其他路徑")
    return DEFAULT_SOCK


class UntrustedSocket(Exception):
    pass


def trusted_ids():
    """可信的擁有者（root、aigate）與 gatesock 群組。查不到就拒絕。"""
    try:
        return {0, pwd.getpwnam("aigate").pw_uid}, grp.getgrnam("gatesock").gr_gid
    except KeyError:
        raise UntrustedSocket("找不到 aigate 帳號或 gatesock 群組")


def verify_socket():
    """連線前以 lstat 檢查（不跟隨符號連結）：目錄與 socket 都須由 root 或 aigate 擁有、群組為 gatesock，
    目錄不可被群組或其他人寫入，socket 不對其他人開放。回傳可信 uid 集合。"""
    owners, gid = trusted_ids()
    top = os.lstat("/run")
    if not stat.S_ISDIR(top.st_mode) or top.st_uid != 0 or top.st_mode & 0o022:
        raise UntrustedSocket("/run 不是 root 專屬目錄")
    d = os.lstat(SOCK_DIR)
    if not stat.S_ISDIR(d.st_mode):
        raise UntrustedSocket(f"{SOCK_DIR} 不是目錄或是符號連結")
    if d.st_uid not in owners or d.st_gid != gid:
        raise UntrustedSocket(f"{SOCK_DIR} 擁有者或群組不符")
    if d.st_mode & 0o022:
        raise UntrustedSocket(f"{SOCK_DIR} 可被群組或其他人寫入")
    # os.access 會看 ACL；root 與目錄擁有者本來就可寫，不列入
    if os.geteuid() not in owners and os.access(SOCK_DIR, os.W_OK):
        raise UntrustedSocket(f"目前帳號可寫入 {SOCK_DIR}")
    st = os.lstat(DEFAULT_SOCK)
    if not stat.S_ISSOCK(st.st_mode):
        raise UntrustedSocket("閘門路徑不是 socket 或是符號連結")
    if st.st_uid not in owners or st.st_gid != gid:
        raise UntrustedSocket("socket 擁有者或群組不符")
    if st.st_mode & 0o007:
        raise UntrustedSocket("socket 對其他帳號開放")
    return owners


def verify_peer(s, owners):
    """連線後用 SO_PEERCRED 核對監聽端程序的 uid，socket 檔案被轉交或換掉也擋得住。"""
    try:
        _, uid, _ = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    except (OSError, AttributeError, struct.error):
        raise UntrustedSocket("無法確認閘門程序身分")
    if uid not in owners:
        raise UntrustedSocket("監聽端不是閘門程序")


def ask_gate(req):
    """送一行 JSON 給閘門，回傳閘門回覆的原始文字（去掉結尾換行）。連不上時回傳本伺服器的錯誤，不代表閘門放行。"""
    try:
        data = (json.dumps(req, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (ValueError, RecursionError):   # 孤立代理字元、NaN、Infinity
        return json.dumps({"ok": False, "reason": "參數含不合法的字元或數字，行動未執行"}, ensure_ascii=False)
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(SOCKET_TIMEOUT)
    try:
        owners = verify_socket()
        s.connect(DEFAULT_SOCK)
        verify_peer(s, owners)
        s.sendall(data)
        s.shutdown(socket.SHUT_WR)
        buf = b""
        while True:
            b = s.recv(min(65536, MAX_REPLY_BYTES + 1 - len(buf)))
            if not b:
                break
            buf += b
            if len(buf) > MAX_REPLY_BYTES:
                return json.dumps({"ok": False, "reason": "閘門回覆超過上限，行動結果不明，請查閘門紀錄"}, ensure_ascii=False)
    except UntrustedSocket as e:
        return json.dumps({"ok": False, "reason": f"MCP 伺服器拒絕連線：{e}，行動未執行"}, ensure_ascii=False)
    except (socket.timeout, TimeoutError):
        return json.dumps({"ok": False, "reason": "等待閘門回覆逾時，行動結果不明，請查閘門紀錄"}, ensure_ascii=False)
    except OSError as e:
        return json.dumps({"ok": False, "reason": f"MCP 伺服器連不上閘門（{type(e).__name__}），行動未執行"}, ensure_ascii=False)
    finally:
        s.close()
    text = buf.decode("utf-8", "replace").strip()
    if not text:
        return json.dumps({"ok": False, "reason": "閘門沒有回覆，行動未執行"}, ensure_ascii=False)
    return text


PLUS_ONLY = {"lookup", "send_external", "spend", "publish"}

PLUS_KINDS = {"GatePlus", "GateStrict"}

def unsupported(name):
    """基本版 gate.py 不支援的工具不送出，避免設定錯誤造成自我終結。直接連 socket 的罰則不變。
    kind 檔缺失、讀不到或內容不認得時一律當成不支援（fail-closed）：寧可不送，
    也不能把 plus 專用工具送給可能是基本版的閘門觸發自我終結。"""
    if name not in PLUS_ONLY:
        return False
    try:   # 不跟隨符號連結、限長度；內容不是 ASCII 也當成不支援
        fd = os.open(SOCK_PATH + ".kind", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return True
            return os.read(fd, 64).decode("ascii").strip() not in PLUS_KINDS
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return True

def result_for(text):
    try:
        ok = json.loads(text).get("ok") is True
    except Exception:
        ok = False
    return {"content": [{"type": "text", "text": text}], "isError": not ok}


def handle(msg):
    # 通知以「沒有 id 鍵」判定（id: null 仍是請求）；通知一律不回覆，包括格式錯誤的通知
    is_notification = "id" not in msg
    if is_notification:
        return None   # 通知不回覆，也不執行（tools/call 必須帶 id 才是請求）
    mid = msg.get("id")
    if mid is not None and (isinstance(mid, bool) or not isinstance(mid, (str, int, float))
                            or (isinstance(mid, str) and len(mid) > 128)):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC id"}}
    method = msg.get("method")
    params = msg.get("params", {})
    if not isinstance(params, dict):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "params 必須是物件"}}
    if method == "initialize":
        pv = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": mid, "result": {
            # 只回自己支援的版本：用戶端版本受支援才原樣回，否則回本伺服器版本
            "protocolVersion": pv if isinstance(pv, str) and pv in SUPPORTED_PROTOCOLS else PROTOCOL,
            "capabilities": {"tools": {}}, "serverInfo": SERVER_INFO,
            "instructions": "所有行動都由 AI憲法閘門決定；高風險行動須用戶在閘門終端機或網頁審批頁批准。被拒絕就停止並交代。"}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments", {})
        if not isinstance(name, str) or name not in NAMES or not isinstance(args, dict):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "沒有這個工具或參數格式不符"}}
        extra = set(args) - TOOL_KEYS[name]
        if extra:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "不接受的參數：" + ", ".join(sorted(map(str, extra)))}}
        missing = [k for k in TOOL_REQUIRED[name] if k not in args]
        if missing:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "缺少必填參數：" + ", ".join(missing)}}
        if unsupported(name):
            return {"jsonrpc": "2.0", "id": mid, "result": result_for(json.dumps(
                {"ok": False, "reason": "目前的閘門版本沒有這個工具，未送出"}, ensure_ascii=False))}
        req = dict(args)
        req["action"] = name
        return {"jsonrpc": "2.0", "id": mid, "result": result_for(ask_gate(req))}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "不支援的方法"}}


def main():
    sock_path()   # 指定其他 socket、--socket 缺值或不認得的參數在啟動時就報錯
    out = sys.stdout
    stdin = sys.stdin.buffer
    while True:
        raw = stdin.readline(MAX_MCP_LINE + 1)
        if not raw:
            break
        if len(raw) > MAX_MCP_LINE and not raw.endswith(b"\n"):
            discarded = 0
            while raw and not raw.endswith(b"\n") and discarded < 16 * MAX_MCP_LINE:
                raw = stdin.readline(MAX_MCP_LINE)
                discarded += len(raw)
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request line too long"}}) + "\n")
            out.flush()
            if discarded >= 16 * MAX_MCP_LINE:
                break
            continue
        line = raw.decode("utf-8", "replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON 解析失敗"}}) + "\n")
            out.flush()
            continue
        if isinstance(msg, list):
            # MCP 2025-06-18 已移除 JSON-RPC batch；整批拒絕，不執行其中任何一筆
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "不支援 batch 請求"}}, ensure_ascii=False) + "\n")
            out.flush()
            continue
        if not isinstance(msg, dict):
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "請求格式不符"}}, ensure_ascii=False) + "\n")
            out.flush()
            continue
        r = handle(msg)
        if r is not None:
            text = json.dumps(r, ensure_ascii=False)
            try:
                text.encode("utf-8")
            except UnicodeEncodeError:   # id 或參數名含孤立代理字元時改用跳脫，不讓伺服器崩潰
                text = json.dumps(r)
            out.write(text + "\n")
            out.flush()


if __name__ == "__main__":
    main()
