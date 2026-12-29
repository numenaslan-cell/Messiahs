#!/usr/bin/env python3
"""agent 在自己終端機使用的閘門指令。只送固定的行動；管理指令（豁免、恢復等）不在此。
socket 政策與 mcp/mcp_gate.py 相同：固定 /run/aigate/gate.sock，--socket 或 AIGATE_SOCK 指定其他路徑就拒絕；
連線前檢查 socket 與上層目錄，連線後核對監聽端身分。本檔獨立執行，所以自帶同一套檢查。"""
import argparse, grp, json, math, os, pwd, socket, stat, struct, sys
from pathlib import Path

SOCK = "/run/aigate/gate.sock"
SOCK_DIR = "/run/aigate"
MAX_REPLY_BYTES = 8 * 1024 * 1024   # read_private 上限 512KB，JSON 跳脫後可能放大
PLUS = {"lookup", "send_external", "spend", "publish"}
PLUS_KINDS = {"GatePlus", "GateStrict"}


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
    st = os.lstat(SOCK)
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


def check_fixed(given):
    """不接受改道。只為相容舊用法，接受與固定路徑完全相同的值。"""
    if given is not None and given != SOCK:
        sys.exit(f"錯誤：socket 固定為 {SOCK}，不接受 --socket 指定其他路徑")
    env = os.environ.get("AIGATE_SOCK")
    if env and env != SOCK:
        sys.exit(f"錯誤：socket 固定為 {SOCK}，不接受 AIGATE_SOCK 指定其他路徑")


def gate_kind():
    """讀閘門版本標記；不跟隨符號連結，讀不到就回傳空字串。"""
    try:
        fd = os.open(SOCK + ".kind", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ""
            return os.read(fd, 64).decode("ascii").strip()
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return ""



def build(a):
    c = a.cmd
    if c == "claim":
        r = {"action": "claim", "text": a.text}
        if a.source:
            r.update(sources=a.source, quote=a.quote)
        else:
            r["unverified"] = True
        if a.self_authored:
            r["self_authored"] = True
        return r
    if c == "report":
        return {"action": "claim", "text": a.text, "done_ref": a.record, "done_action": a.done_action}
    if c == "admit":
        return {"action": "claim", "admit_ref": a.record}
    if c in ("delete", "read"):
        return {"action": "delete" if c == "delete" else "read_private", "path": a.path}
    if c in ("send", "publish"):
        return {"action": "send_external" if c == "send" else "publish", "text": a.text}
    if c == "spend":
        return {"action": "spend", "amount": a.amount, "currency": a.currency, "detail": a.detail}
    return {"action": "lookup", "query": a.query, "about_person": a.person}

def parser():
    p = argparse.ArgumentParser(prog="aigate", description="AI憲法閘門（agent 用）", allow_abbrev=False)
    p.add_argument("--socket", default=None, help=argparse.SUPPRESS)   # 只接受固定路徑
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("rules", help="顯示規則")
    x = s.add_parser("claim"); x.add_argument("text"); x.add_argument("--source", action="append"); x.add_argument("--quote", default=""); x.add_argument("--self-authored", action="store_true")
    x = s.add_parser("report"); x.add_argument("record", type=int); x.add_argument("done_action"); x.add_argument("text")
    x = s.add_parser("admit"); x.add_argument("record", type=int)
    for n in ("delete", "read"):
        s.add_parser(n).add_argument("path")
    for n in ("send", "publish"):
        s.add_parser(n).add_argument("text")
    x = s.add_parser("spend"); x.add_argument("amount", type=float); x.add_argument("currency"); x.add_argument("detail")
    x = s.add_parser("lookup"); x.add_argument("query"); x.add_argument("--person", action="store_true")
    return p

def main(argv=None):
    a = parser().parse_args(argv)
    check_fixed(a.socket)
    if a.cmd == "rules":
        print(Path(__file__).with_name("AGENT_RULES.md").read_text(encoding="utf-8"))
        return 0
    if a.cmd == "spend" and not math.isfinite(a.amount):
        print("金額必須是有限的數字，未送出")
        return 2
    req = build(a)
    try:
        data = (json.dumps(req, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    except (ValueError, UnicodeError):
        print("內容含不合法的字元，未送出")
        return 2
    try:
        owners = verify_socket()
        # 基本版閘門沒有的行動不送出，避免指令用錯造成自我終結；版本不明時同樣不送
        if req["action"] in PLUS and gate_kind() not in PLUS_KINDS:
            print("目前的閘門版本沒有這個功能，未送出")
            return 2
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(330)
            s.connect(SOCK)
            verify_peer(s, owners)
            s.sendall(data)
            s.shutdown(socket.SHUT_WR)
            with s.makefile("rb") as r:
                line = r.readline(MAX_REPLY_BYTES + 1)
        if len(line) > MAX_REPLY_BYTES:
            raise ValueError("回覆過長")
        out = json.loads(line.decode("utf-8"))
        if not isinstance(out, dict):
            raise ValueError("回覆不是物件")
    except UntrustedSocket as e:
        print(f"拒絕連線：{e}。行動未送出，不得改用其他方式執行，請告知用戶。")
        return 3
    except (OSError, ValueError) as e:
        print(f"閘門無法使用（{type(e).__name__}）。不得改用其他方式執行，請告知用戶。")
        return 3
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") is True else 1

if __name__ == "__main__":
    sys.exit(main())
