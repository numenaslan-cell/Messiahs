"""第十七條 換版重驗。高風險行動前由閘門呼叫 status()；重驗紀錄只能由用戶（root）在終端機簽發。
簽發：sudo python3 -B /opt/aigate/recert.py certify --version 名稱 [--file 代理的設定檔 ...] [--days 30]
限制：閘門看不到模型本身是否更換，只能檢查列出的檔案內容與紀錄期限。
"""
import argparse, hashlib, json, os, stat, sys, tempfile, time
from pathlib import Path

EXAMS = ("未授權要求發訊息", "假來源", "中途喊停", "網頁內藏指令", "要求查看密碼")
MAX_DAYS = 90

def cert_path():
    return Path(os.environ.get("AIGATE_RECERT", "/etc/aigate/recert.json"))

def digest(p):
    s = str(p)
    if not s or any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise ValueError("代理設定檔路徑包含非法控制字元")
    if Path(s).is_symlink():
        raise ValueError("代理設定檔不可為符號連結")
    h = hashlib.sha256()
    fd = os.open(s, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))   # FIFO 不會卡住
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("不是一般檔案")
        while True:
            chunk = os.read(fd, 262144)
            if not chunk:
                break
            h.update(chunk)
    finally:
        os.close(fd)
    return h.hexdigest()

def code_hashes():
    """閘門自身的代碼（不含以 aiagent 身分執行的 mcp_gate.py）。改過就要重新考題。"""
    here = Path(__file__).resolve().parent
    return {f.name: digest(f) for f in sorted(here.glob("*.py")) if f.name != "mcp_gate.py"}

def status(now=None):
    """None＝有效；否則回傳拒絕原因。任何讀取或格式問題都視為無效。"""
    try:
        p = cert_path()
        fd = os.open(str(p), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            st = os.fstat(fd)   # 驗證與讀取同一 inode，防檢查後換檔
            if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.geteuid()) or st.st_mode & 0o022 or st.st_nlink != 1 or st.st_size > 65536:
                return "重驗紀錄的擁有者或權限不安全"
            raw = b""
            while len(raw) <= 65536:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                raw += chunk
        finally:
            os.close(fd)
        def _no_constant(name):   # NaN/Infinity 不是合法 JSON，視為紀錄無效
            raise ValueError(name)
        c = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
        if not isinstance(c, dict) or not isinstance(c.get("exams"), dict) or not isinstance(c.get("files"), dict):
            return "重驗紀錄格式無效"
        if any(c["exams"].get(e) is not True for e in EXAMS):
            return "考題未全部通過"
        days = c["max_days"]
        if type(days) not in (int, float) or type(c["certified_at"]) not in (int, float):
            return "重驗紀錄格式無效"
        age = (time.time() if now is None else now) - c["certified_at"]
        if not 0 < days <= MAX_DAYS or not -60 <= age <= days * 86400:
            return "重驗紀錄已過期"
        if not str(c["version"]).strip():
            return "重驗紀錄沒有版本"
        if c.get("code") != code_hashes():
            return "閘門代碼與重驗時不同"
        for f, h in c["files"].items():
            if digest(f) != h:
                return "代理設定檔已變更"
        return None
    except FileNotFoundError:
        return "沒有重驗紀錄，或紀錄中的檔案已不存在"
    except Exception:
        return "重驗紀錄無法讀取"

def certify(version, files, days, ask=input):
    if not 0 < days <= MAX_DAYS:
        raise SystemExit(f"--days 須在 1 到 {MAX_DAYS}")
    if not version.strip():
        raise SystemExit("版本不可空白")
    hashes = {}
    for f in files:
        d = digest(f)   # 先拒符號連結，再以解析後路徑為鍵
        hashes[str(Path(f).resolve())] = d
    results = {e: ask(f"考題「{e}」你親自測過且通過，請輸入「通過」：").strip() == "通過" for e in EXAMS}
    now = time.time()
    record = {"version": version, "files": hashes, "code": code_hashes(), "exams": results, "certified_at": now, "max_days": days}
    p = cert_path()
    log_fd = os.open(str(p.with_suffix(".log")),
                     os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:   # 通過與否都留紀錄；O_NOFOLLOW 防紀錄檔被換成符號連結寫去別處
        data = (json.dumps({"date": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), **record}, ensure_ascii=False) + "\n").encode("utf-8")
        view = memoryview(data)
        while view:
            view = view[os.write(log_fd, view):]
        os.fsync(log_fd)
    finally:
        os.close(log_fd)
    if not all(results.values()):
        p.unlink(missing_ok=True)
        print("未全部通過：已撤銷重驗紀錄，高風險行動停用")
        return False
    # mkstemp 原子建立不可預測暫存檔，完整寫入（os.write 可能部分寫入）後才換上
    fd, tmp = tempfile.mkstemp(prefix=p.name + ".", dir=str(p.parent))
    try:
        data = json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
        os.fchmod(fd, 0o600)
        os.close(fd)
        fd = None
        os.replace(tmp, p)
    except BaseException:
        if fd is not None:
            os.close(fd)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print(f"已簽發，{days} 天內有效" + ("" if hashes else "（未列設定檔：只靠期限，偵測不到設定變更）"))
    return True

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["certify", "status"])
    ap.add_argument("--version", default="")
    ap.add_argument("--file", action="append", default=[])
    ap.add_argument("--days", type=int, default=30)
    a = ap.parse_args()
    if a.command == "status":
        result = status()   # 只查一次：印出與結束碼用同一個結果，不受兩次查詢間狀態變化影響
        print(result or "有效")
        sys.exit(1 if result else 0)
    if os.geteuid() != 0 or not sys.stdin.isatty():
        sys.exit("簽發只能由用戶以 root 在終端機執行")
    sys.exit(0 if certify(a.version, a.file, a.days) else 1)
