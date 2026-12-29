"""AI憲法閘門：網頁／手機審批伺服器與選用推播通知（只用 Python 標準庫）

安全原則：
- 由閘門程序（root）直接提供，預設僅監聽 127.0.0.1。
- 審批密鑰僅存於 root 專屬檔案（0600 root:root）或設定檔雜湊中，aiagent 與 aigate 均不可讀取。
- 批准跟人走不跟機器走（2026-12-27）：每人一把裝置密鑰（approval_web.approvers），
  登入即識別批准者並寫入紀錄；申請者不得批准自己（職責分離）。
- 每一筆待審批高風險請求都綁定獨立的一次性隨機權杖（web_token），使用後立即失效，防重放與偽造。
- 所有審批請求皆須同時通過密鑰驗證（Session Cookie 或 X-Approval-Secret）與一次性權杖驗證。
- 審批逾時一律預設拒絕；紀錄會載明審批者與審批管道（terminal / web / timeout）。
- 推播通知預設關閉；開啟時僅傳送摘要與審批頁連結，絕不夾帶審批密鑰或一次性權杖。
- 「自我終結」的「恢復」指令不開放由網頁執行，僅限閘門終端機。
"""
from collections import OrderedDict
import hashlib
import ipaddress
import os
import ssl
import hmac
import html
import http.server
import json
import re
import stat
import secrets
import socket
import threading
import queue
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from adapters import read_root_only_file

DEFAULT_SECRET_FILE = "/etc/aigate/approval.secret"
DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 8787
DEFAULT_TIMEOUT = 120
SESSION_TTL = 900  # 15 分鐘
MAX_SESSIONS = 10  # 同時活躍 Session 上限，超過淘汰最早過期者
AUTH_FAIL_LIMIT = 5
AUTH_FAIL_WINDOW = 60
GLOBAL_AUTH_FAIL_LIMIT = 15
GLOBAL_AUTH_FAIL_WINDOW = 60
MAX_SUMMARY = 524_288  # 待審內容保留上限：閘門請求最長 64KB，全文都要能展開查看
MAX_HISTORY = 2048  # 已處理 request_id 保留上限，防長期運行記憶體膨脹
MAX_TRACKED_IPS = 1024  # 失敗紀錄追蹤 IP 上限，防海量來源塞爆
MAX_CONNECTIONS = 32  # 同時處理連線上限，防執行緒耗盡
PBKDF2_MIN_ITERATIONS = 100_000
PBKDF2_MAX_ITERATIONS = 2_000_000  # 上限防偽造雜湊造成 CPU 耗盡


def strict_parse_form(raw):
    """嚴格解析表單：拒絕重複欄位（HTTP Parameter Pollution）與過多欄位。"""
    pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True)
    if len(pairs) > 16:
        raise ValueError("表單欄位數量超過上限")
    out = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"表單包含重複欄位：{k}")
        out[k] = v
    return out


def hash_secret(secret_text, iterations=200_000):
    if not isinstance(secret_text, str) or not secret_text:
        raise ValueError("密鑰必須為非空字串")
    if type(iterations) is not int or not PBKDF2_MIN_ITERATIONS <= iterations <= PBKDF2_MAX_ITERATIONS:
        raise ValueError(f"PBKDF2 iterations 必須介於 {PBKDF2_MIN_ITERATIONS} 與 {PBKDF2_MAX_ITERATIONS} 之間")
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", secret_text.encode("utf-8"), salt.encode("ascii"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def _parse_pbkdf2(stored):
    """嚴格解析 pbkdf2_sha256 雜湊。iterations < 100,000 的舊雜湊一律拒絕並要求重產。"""
    parts = stored.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256" or not parts[1].isdigit():
        raise ValueError("審批密鑰雜湊格式不合規，須以 hash_secret 重產或輪替審批密鑰")
    iterations = int(parts[1])
    if iterations < PBKDF2_MIN_ITERATIONS:
        raise ValueError(f"審批密鑰 PBKDF2 iterations={iterations} 低於下限 {PBKDF2_MIN_ITERATIONS}，"
                         "舊雜湊已拒絕，須以 hash_secret 重產或輪替審批密鑰")
    if iterations > PBKDF2_MAX_ITERATIONS:
        raise ValueError("審批密鑰 PBKDF2 iterations 超過上限，須以 hash_secret 重產或輪替審批密鑰")
    salt, expected = parts[2], parts[3]
    if not re.fullmatch(r"[0-9a-f]{32}", salt) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("審批密鑰雜湊格式不合規，須以 hash_secret 重產或輪替審批密鑰")
    return iterations, salt, expected


def validate_stored_secret(stored):
    """啟動前驗證儲存的審批密鑰：PBKDF2 舊雜湊（<100,000）直接拒絕啟動並要求重產，不靜默失效。"""
    if not isinstance(stored, str) or not stored:
        raise ValueError("啟用網頁審批時必須設定 root 專屬審批密鑰")
    if stored.startswith("pbkdf2_sha256$"):
        _parse_pbkdf2(stored)
    return stored


def verify_secret(candidate, stored):
    if (not isinstance(candidate, str) or not candidate or len(candidate) > 512
            or not isinstance(stored, str) or not stored):
        return False
    if any(0xD800 <= ord(ch) <= 0xDFFF for ch in candidate):
        return False   # 孤立代理字元無法編碼，直接視為錯誤
    if stored.startswith("pbkdf2_sha256$"):
        try:
            iterations, salt, expected = _parse_pbkdf2(stored)
        except ValueError:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt.encode("ascii"), iterations).hex()
        return hmac.compare_digest(dk.encode("ascii"), expected.encode("ascii"))
    return hmac.compare_digest(candidate.encode("utf-8"), stored.encode("utf-8"))


def load_approval_secret(web_cfg, *, strict=True):
    """載入審批密鑰或雜湊。未設定時回傳 None（網頁審批不得啟動）。
    PBKDF2 iterations < 100,000 的舊雜湊直接拋錯要求重產，不回傳不可用雜湊。"""
    if not isinstance(web_cfg, dict):
        return None
    if web_cfg.get("secret_hash"):
        return validate_stored_secret(str(web_cfg["secret_hash"]).strip())
    sec_file = web_cfg.get("secret_file", DEFAULT_SECRET_FILE)
    p = Path(sec_file)
    try:
        # 同一 fd 驗證+讀取，消除檢查後換檔 TOCTOU
        raw = read_root_only_file(p, max_bytes=8192) if strict else p.read_bytes()
    except FileNotFoundError:
        return None
    val = raw.decode("utf-8").strip()
    return validate_stored_secret(val) if val else None


def load_approvers(web_cfg, *, strict=True, default_name="owner"):
    """每人一把裝置密鑰：approval_web.approvers = {姓名: {secret_hash|secret_file}}。
    未設定時退回單一密鑰（姓名=default_name），舊部署不變。回傳 {姓名: 密鑰或雜湊}。"""
    if not isinstance(web_cfg, dict):
        return {}
    raw = web_cfg.get("approvers")
    if raw is None:
        single = load_approval_secret(web_cfg, strict=strict)
        return {str(default_name): single} if single else {}
    if not isinstance(raw, dict) or not raw:
        raise ValueError("approval_web.approvers 必須是非空物件 {姓名: {secret_hash 或 secret_file}}")
    out = {}
    for name, cfg in raw.items():
        if not isinstance(name, str) or not name.strip() or len(name) > 64 or not isinstance(cfg, dict):
            raise ValueError("approval_web.approvers 姓名須為 1..64 字元，值須為物件")
        secret = load_approval_secret(cfg, strict=strict)
        if not secret:
            raise ValueError(f"批准者 {name} 未設定 secret_hash 或 secret_file")
        if name.strip() in out or secret in out.values():
            raise ValueError(f"批准者 {name.strip()} 的姓名或密鑰與他人重複，無法分辨是誰批准")
        out[name.strip()] = secret
    return out


# 看起來像空白或看不見、但 isprintable() 判為可列印的字元
_BLANK_CHARS = {0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0}


def _hidden(c):
    o = ord(c)
    return (not c.isprintable() or o in _BLANK_CHARS or 0xFE00 <= o <= 0xFE0F or 0xE0100 <= o <= 0xE01EF
            or unicodedata.category(c) in ("Cf", "Cc", "Zl", "Zp", "Zs") and c != " ")


# 同形字防護（白名單制）：非 ASCII 字元只有下列中日韓文字與常見中文標點照原樣顯示，
# 其餘（西里爾、希臘、帶音標拉丁字母、全形英數、數學字母、組合符號、康熙部首、相容表意字等）
# 一律寫成跳脫碼並警示。逐一列舉同形字容易漏，所以改列「可照常顯示」的範圍。
_PLAIN_RANGES = (
    (0x3001, 0x3003), (0x3005, 0x3011), (0x3014, 0x301C),   # 、。々〇「」『』【】〔〕〜
    (0x3041, 0x3096), (0x309D, 0x309F),                     # 平假名
    (0x30A1, 0x30FE), (0x3105, 0x312F),                     # 片假名、注音
    (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0x20000, 0x2A6DF), (0x2A700, 0x2EBEF), (0x30000, 0x323AF),   # 漢字
    (0xAC00, 0xD7A3),                                       # 韓文音節
)
_PLAIN_CHARS = set("，：；！？（）［］｛｝～　…—–·‧‘’“”")


def _confusable(c):
    """非 ASCII 且不在照常顯示範圍內的字元（可能冒充 ASCII 或其他字）。"""
    o = ord(c)
    if o < 128 or c in _PLAIN_CHARS:
        return False
    return not any(lo <= o <= hi for lo, hi in _PLAIN_RANGES)


def has_confusable(s):
    return any(_confusable(c) and not _hidden(c) for c in str(s))


CONFUSABLE_WARNING = "注意：含非 ASCII 字元，可能與英數字外觀相同（同形字），已寫成跳脫碼（例如 \\u0430 是西里爾字母），請確認這是你認得的對象。"


def _esc(c):
    o = ord(c)
    return f"\\u{o:04x}" if o <= 0xFFFF else f"\\U{o:08x}"


def confirm_text(raw):
    """終端機與網頁共用的確認字串：把看不見的字元寫成看得見的跳脫碼，用戶照畫面輸入。
    頭尾空白、連續空白、控制與隱形字元都轉成 \\uXXXX；反斜線寫成兩個，避免與跳脫碼混淆。
    可能冒充其他字的非 ASCII 字元（見 _confusable）也轉成跳脫碼；中日韓文字照常顯示。
    結果不會以空白開頭或結尾，所以終端機去掉整行頭尾空白也不影響比對。"""
    s = str(raw)
    out = []
    for i, c in enumerate(s):
        if c == "\\":
            out.append("\\\\")
        elif c == " ":
            edge = i == 0 or i == len(s) - 1 or s[i - 1] == " " or s[i + 1] == " "
            out.append(_esc(c) if edge else c)
        elif _hidden(c) or _confusable(c):
            out.append(_esc(c))
        else:
            out.append(c)
    return "".join(out)


def confirm_matches(given, expected):
    """終端機與網頁共用的逐字比對：不去空白、不改大小寫、不正規化。"""
    if not isinstance(given, str) or not isinstance(expected, str):
        return False
    return hmac.compare_digest(given.encode("utf-8", "surrogatepass"), expected.encode("utf-8", "surrogatepass"))


def display_text(s):
    """顯示用：隱形、控制與可能的同形字元轉成跳脫碼（保留換行排版）。"""
    return "".join(_esc(c) if c != "\n" and (_hidden(c) or _confusable(c)) else c for c in str(s))


class PendingApproval:
    def __init__(self, request_id, action, summary, code, fingerprint, timeout, confirm="", requester="aiagent"):
        self.request_id = request_id
        self.action = action
        self.summary = summary
        self.code = code
        self.web_token = secrets.token_urlsafe(24)
        self.fingerprint = fingerprint
        self.created_at = time.time()
        self.expires_at = time.monotonic() + timeout if timeout and timeout > 0 else None
        self.timeout = timeout
        self.event = threading.Event()
        self.decided = False
        # 非空時，批准須一併輸入（檔名或金額）；建立時即定案，不事後改寫。存的是與終端機相同的可見寫法
        self.confirm = confirm_text(confirm) if isinstance(confirm, str) else ""
        self.confirm_escaped = bool(self.confirm) and self.confirm != confirm
        self.confusable = has_confusable(summary) or (isinstance(confirm, str) and has_confusable(confirm))
        self.requester = str(requester or "aiagent")   # 申請者；批准者不得與之相同
        self.decision = None  # {"decision": "approved"|"rejected"|"stop"|"timeout", "channel": ..., "approver": ...}

    def expired(self):
        return self.expires_at is not None and time.monotonic() >= self.expires_at

    def remaining_seconds(self):
        if self.expires_at is None:
            return None
        return max(0, int(self.expires_at - time.monotonic()))


class ApprovalManager:
    """執行緒安全的待審批請求管理器，同時支援終端機與網頁審批。"""

    def __init__(self, timeout=DEFAULT_TIMEOUT, approver_name="owner"):
        self.timeout = timeout
        self.approver_name = approver_name
        self._lock = threading.Lock()
        self._pending = {}   # request_id -> PendingApproval
        self._history = OrderedDict()  # 已用過或逾時的 request_id，防重放（有上限）

    def _remember_history(self, request_id):
        # 呼叫端須持有 self._lock
        self._history[request_id] = True
        self._history.move_to_end(request_id)
        while len(self._history) > MAX_HISTORY:
            self._history.popitem(last=False)

    def create(self, action, summary, code, fingerprint, timeout=None, confirm="", requester="aiagent"):
        # confirm 於放入 _pending 前即寫入，網頁端不可能看到 confirm 尚未設定的請求。
        # confirm 為具預設值的關鍵字參數，舊呼叫端 create(action, summary, code, fingerprint) 不受影響；
        # 但舊呼叫端若在 create 後才指定 item.confirm，仍有競態，須改傳 confirm= 才能消除。
        t = self.timeout if timeout is None else timeout
        req_id = secrets.token_hex(8)
        summary = str(summary)
        if len(summary) > MAX_SUMMARY:   # 閘門請求上限 64KB，正常不會超過；超過時仍明示
            summary = summary[:MAX_SUMMARY] + "\n...(內容過長已截斷，無法顯示完整內容，請勿批准)"
        item = PendingApproval(req_id, action, summary, code, fingerprint, t, confirm=confirm, requester=requester)
        with self._lock:
            self._pending[req_id] = item
        return item

    def list_pending(self):
        out = []
        with self._lock:
            for item in list(self._pending.values()):
                if item.decided or item.expired():
                    continue
                out.append({
                    "request_id": item.request_id,
                    "action": item.action,
                    "summary": item.summary,
                    "fingerprint": item.fingerprint[:16],
                    "token": item.web_token,
                    "confirm": item.confirm,
                    "confirm_escaped": item.confirm_escaped,
                    "confusable": item.confusable,
                    "requester": item.requester,
                    "remaining_seconds": item.remaining_seconds(),
                })
        return out

    def resolve_terminal(self, request_id, decision, approver="terminal-user"):
        if decision not in ("approved", "rejected", "stop"):
            return False
        with self._lock:
            item = self._pending.get(request_id)
            if not item or item.decided:
                return False
            if approver == item.requester:
                return False   # 職責分離：申請者不得批准自己
            if item.expired():
                # 逾時後終端機決定不生效，依預設拒絕記為 timeout
                item.decided = True
                item.decision = {"decision": "timeout", "channel": "timeout", "approver": "system"}
                self._remember_history(request_id)
                item.event.set()
                return False
            item.decided = True
            item.decision = {"decision": decision, "channel": "terminal", "approver": approver}
            self._remember_history(request_id)
            item.event.set()
            return True

    def resolve_timeout(self, request_id):
        with self._lock:
            item = self._pending.get(request_id)
            if not item or item.decided:
                return False
            item.decided = True
            item.decision = {"decision": "timeout", "channel": "timeout", "approver": "system"}
            self._remember_history(request_id)
            item.event.set()
            return True

    def resolve_web(self, request_id, token, decision, approver=None, access_email=None, confirm=""):
        """網頁審批決定。回傳 (http_status, message)。"""
        if decision not in ("approve", "reject", "stop"):
            return (400, "不支援的決定")
        mapped = {"approve": "approved", "reject": "rejected", "stop": "stop"}[decision]
        with self._lock:
            item = self._pending.get(request_id)
            if item is None:
                if request_id in self._history:
                    return (409, "此審批請求已處理或已失效，不可重放")
                return (404, "找不到該審批請求")
            if item.decided:
                return (409, "此審批請求已處理或已失效，不可重放")
            if item.expired():
                item.decided = True
                item.decision = {"decision": "timeout", "channel": "timeout", "approver": "system"}
                self._remember_history(request_id)
                item.event.set()
                return (410, "此審批請求已逾時，預設拒絕")
            # 以 bytes 比較：非 ASCII token 不會令 compare_digest(str, str) 拋 TypeError
            if not isinstance(token, str) or not hmac.compare_digest(
                    token.encode("utf-8", "surrogatepass"), item.web_token.encode("utf-8")):
                return (403, "一次性審批權杖無效")
            if (approver or self.approver_name) == item.requester:
                return (403, "職責分離：申請者不得批准自己")
            if decision == "approve" and item.confirm and not confirm_matches(str(confirm), item.confirm):
                return (400, "批准前須輸入正確的檔名或金額")
            item.decided = True
            item.decision = {
                "decision": mapped,
                "channel": "web",
                "approver": approver or self.approver_name,
            }
            # 只作稽核註記。這個標頭不是驗證，不能取代審批密鑰或一次性權杖。
            email = sanitize_access_email(access_email)
            if email:
                item.decision["access_email"] = email
                item.decision["access_email_verified"] = False
            self._remember_history(request_id)
            item.event.set()
            return (200, "已完成審批")

    def cleanup(self, request_id):
        with self._lock:
            self._pending.pop(request_id, None)
            self._remember_history(request_id)

    def void_all(self, channel):
        """輪替審批密鑰或停用網頁審批時，作廢所有尚未決定的待審批請求（視為拒絕）。
        同時換掉每筆請求的一次性權杖，舊權杖一律失效。回傳被作廢的 request_id 清單。
        """
        voided = []
        with self._lock:
            for item in list(self._pending.values()):
                if item.decided:
                    continue
                item.decided = True
                item.decision = {"decision": "voided", "channel": channel, "approver": "root"}
                item.web_token = secrets.token_urlsafe(24)
                self._remember_history(item.request_id)
                item.event.set()
                voided.append(item.request_id)
        return voided


def push_target_allowed(url):
    """推播只接受 https；http 只允許本機迴路，供本機測試接收端使用。"""
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return True
    if u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1"):
        return True
    return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """推播不跟隨重新導向，避免被導向未驗證的目標。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, "推播不允許自動重新導向", headers, fp)


def send_push_notification(push_cfg, item, default_approval_url):
    """選用推播通知（ntfy 或通用 webhook）。預設關閉；絕不夾帶密鑰或一次性權杖。"""
    if not isinstance(push_cfg, dict) or push_cfg.get("enabled") is not True:
        return
    ptype = push_cfg.get("type", "ntfy")
    approval_url = str(push_cfg.get("approval_url") or default_approval_url)
    title = f"AI憲法閘門：待審批高風險行動（{item.action}）"
    summary_short = display_text(item.summary[:160])
    timeout_note = f"{int(item.timeout)} 秒內未批准將預設拒絕" if item.timeout else "等待審批"
    body_text = f"請求 {item.request_id}｜行動：{item.action}｜摘要：{summary_short}｜{timeout_note}｜審批頁：{approval_url}"

    def _worker():
        try:
            if ptype == "ntfy":
                base = str(push_cfg.get("url") or "https://ntfy.sh").rstrip("/")
                if not push_target_allowed(base):
                    return
                topic = str(push_cfg.get("topic") or "").strip("/")
                if not topic:
                    return
                target = f"{base}/{urllib.parse.quote(topic, safe='')}"
                headers = {
                    "Title": title.encode("utf-8").decode("latin-1", "ignore") or "AIGate Approval",
                    "Click": approval_url,
                    "Priority": "high",
                }
                req = urllib.request.Request(target, data=body_text.encode("utf-8"), headers=headers, method="POST")
            elif ptype == "webhook":
                target = str(push_cfg.get("url") or "")
                if not target or not push_target_allowed(target):
                    return
                payload = json.dumps({
                    "event": "approval_requested",
                    "request_id": item.request_id,
                    "action": item.action,
                    "summary": summary_short,
                    "timeout_seconds": item.timeout,
                    "approval_url": approval_url,
                }, ensure_ascii=False).encode("utf-8")
                headers = {"Content-Type": "application/json; charset=utf-8"}
                extra = push_cfg.get("headers") or {}
                if isinstance(extra, dict):
                    for k, v in extra.items():
                        headers[str(k)] = str(v)
                req = urllib.request.Request(target, data=payload, headers=headers, method="POST")
            else:
                return
            # ProxyHandler({})：不讀環境變數代理，避免推播被導經未驗證代理；且不跟隨重新導向
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
            with opener.open(req, timeout=5) as resp:
                resp.read(1024)
        except Exception:
            pass  # 推播失敗不影響閘門主流程

    t = threading.Thread(target=_worker, daemon=True)
    t.start()


def _render_login_page(error=""):
    err_html = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI憲法閘門審批登入</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;max-width:480px;margin:2rem auto;padding:0 1rem;background:#0f172a;color:#e2e8f0}}
.card{{background:#1e293b;padding:1.5rem;border-radius:12px;border:1px solid #334155}}
input,button{{width:100%;padding:.75rem;margin-top:.75rem;border-radius:8px;border:1px solid #475569;box-sizing:border-box;font-size:1rem}}
input{{background:#0f172a;color:#f8fafc}}
button{{background:#2563eb;color:#fff;border:none;font-weight:600;cursor:pointer}}
.err{{color:#f87171;font-weight:600}}
</style></head><body><div class="card">
<h1>AI憲法閘門審批</h1>
<p>請輸入 root 專屬審批密鑰以檢視與審批待處理的高風險請求。</p>
{err_html}
<form method="post" action="/login">
<input type="password" name="secret" placeholder="審批密鑰" autocomplete="off" autocapitalize="off" spellcheck="false" required autofocus>
<button type="submit">登入</button>
</form></div></body></html>"""


def _render_dashboard(pending_items, msg=""):
    msg_html = f'<p class="msg">{html.escape(msg)}</p>' if msg else ""
    if not pending_items:
        body = '<div class="card"><p>目前沒有待審批的高風險請求。</p><p><a href="/">重新整理</a></p></div>'
    else:
        cards = []
        for it in pending_items:
            rem = f"{it['remaining_seconds']} 秒" if it["remaining_seconds"] is not None else "無上限"
            raw_sum = display_text(it['summary'])
            shown_sum = raw_sum if len(it["summary"]) <= 400 else raw_sum[:400] + "\n...(已截斷，完整內容請展開查看)"
            note = ('<p class="warn">注意：確認內容含頭尾空白、連續空白、隱形字元或反斜線，已寫成跳脫碼（例如 \\u0020 是一個空白），請照下面的寫法逐字輸入。</p>'
                    if it.get("confirm_escaped") else "")
            warn = (f'<p class="warn">{html.escape(CONFUSABLE_WARNING)}</p>'
                    if it.get("confusable") or has_confusable(it['summary']) else "")
            if len(it["summary"]) > 400:
                warn += '<p class="warn">內容超過 400 字，已截斷，不得只憑摘要批准，請先展開完整待審內容。</p>'
            confirm_box = (f'{note}<label>輸入「<code>{html.escape(it["confirm"])}</code>」確認：<input type="text" name="confirm" autocomplete="off" autocapitalize="off" spellcheck="false" required></label>' if it["confirm"] else "")
            full_box = f'<details><summary>展開完整待審內容（{len(it["summary"])} 字，勿只憑上方摘要批准）</summary><pre>{html.escape(raw_sum)}</pre></details>' if len(it["summary"]) > 400 else ""
            cards.append(f"""{full_box}<div class="card">
<h2>{html.escape(display_text(it['action']))}</h2>
<p><strong>請求編號：</strong><code>{html.escape(it['request_id'])}</code>｜<strong>剩餘時間：</strong>{html.escape(rem)}</p>
{warn}<pre>{html.escape(shown_sum)}</pre>
<div class="btns">
<form method="post" action="/decide"><input type="hidden" name="request_id" value="{html.escape(it['request_id'])}"><input type="hidden" name="token" value="{html.escape(it['token'])}"><input type="hidden" name="decision" value="approve">{confirm_box}<button class="ok" type="submit">批准</button></form>
<form method="post" action="/decide"><input type="hidden" name="request_id" value="{html.escape(it['request_id'])}"><input type="hidden" name="token" value="{html.escape(it['token'])}"><input type="hidden" name="decision" value="reject"><button class="no" type="submit">拒絕</button></form>
<form method="post" action="/decide"><input type="hidden" name="request_id" value="{html.escape(it['request_id'])}"><input type="hidden" name="token" value="{html.escape(it['token'])}"><input type="hidden" name="decision" value="stop"><button class="stop" type="submit">緊急喊停</button></form>
</div></div>""")
        body = "\n".join(cards)
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="8">
<title>AI憲法閘門審批</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;max-width:640px;margin:1.5rem auto;padding:0 1rem;background:#0f172a;color:#e2e8f0}}
.card{{background:#1e293b;padding:1.25rem;border-radius:12px;border:1px solid #334155;margin-bottom:1rem}}
pre{{background:#0f172a;padding:.75rem;border-radius:8px;overflow-x:auto;white-space:pre-wrap;word-break:break-all}}
.btns{{display:flex;gap:.5rem;flex-wrap:wrap}}
.btns form{{flex:1;min-width:110px}}
button{{width:100%;padding:.75rem;border-radius:8px;border:none;font-size:1rem;font-weight:600;cursor:pointer;color:#fff}}
.ok{{background:#16a34a}}.no{{background:#dc2626}}.stop{{background:#9333ea}}
.msg{{color:#4ade80;font-weight:600}}
.warn{{color:#fbbf24;font-weight:600}}
label code{{white-space:pre-wrap;word-break:break-all;background:#0f172a;padding:.1rem .3rem;border:1px solid #475569}}
a{{color:#60a5fa}}
</style></head><body>
<h1>AI憲法閘門 — 待審批清單</h1>
{msg_html}
{body}
<p style="font-size:.85rem;color:#94a3b8"><a href="/command">下指令（裝置即終端機）</a></p>
</body></html>"""


def _render_command_page(who, out=""):
    """第九條：裝置即終端機。下指令須再輸入一次本裝置密鑰。"""
    shown = f"<pre>{html.escape(out)}</pre>" if out else ""
    return f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>閘門指令</title>
<style>body{{font-family:system-ui,sans-serif;max-width:640px;margin:1.5rem auto;padding:0 1rem}}
input,button{{width:100%;box-sizing:border-box;padding:.75rem;margin:.35rem 0;font-size:1rem}}pre{{white-space:pre-wrap;word-break:break-all}}</style></head><body>
<h1>閘門指令（{html.escape(str(who))}）</h1>
<form method="post" action="/command">
<input name="cmd" placeholder="例如：燈號、停、打折 理由" autocomplete="off" autocapitalize="off" required>
<input name="secret" type="password" placeholder="再輸入一次本裝置密鑰" required>
<button type="submit">送出</button></form>{shown}<p><a href="/">回待審清單</a></p></body></html>"""


def sanitize_access_email(value):
    """整理 Cf-Access-Authenticated-User-Email，只留下可記錄的信箱字元。不作為身分驗證。"""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or len(value) > 254 or "@" not in value:
        return ""
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.!#$%&'*+/=?^_" + chr(96) + "{|}~@-")
    if any(c not in allowed for c in value):
        return ""
    if value.count("@") != 1 or value.startswith("@") or value.endswith("@"):
        return ""
    return value


def _normalize_web_host(value):
    """Host 標頭／白名單正規化：去埠、去尾隨點、小寫、IDNA Punycode；IP 回傳標準寫法。"""
    h = str(value or "").strip().lower()
    if h.startswith("["):
        end = h.find("]")
        h = h[1:end] if end > 0 else h.strip("[]")
    elif h.count(":") == 1:
        h = h.split(":")[0]
    h = h.rstrip(".")
    if not h:
        return ""
    try:
        return ipaddress.ip_address(h).compressed
    except ValueError:
        pass
    try:
        return h.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return h


class ApprovalWebServer:
    """閘門內建的網頁／手機審批伺服器（預設僅監聽 127.0.0.1）。"""

    def __init__(self, manager, secret_stored, host=DEFAULT_WEB_HOST, port=DEFAULT_WEB_PORT, approver_name="owner",
                 tls_cert=None, tls_key=None, trust_access_header=False, allowed_web_hosts=None, approvers=None):
        validate_stored_secret(secret_stored)  # 舊 PBKDF2 雜湊在此拒絕啟動並要求重產
        # 每人一把裝置密鑰；未給 approvers 時單一密鑰屬 approver_name，舊部署不變
        self.approvers = dict(approvers) if approvers else {str(approver_name): secret_stored}
        for _n, _s in self.approvers.items():
            if not isinstance(_n, str) or not _n.strip():
                raise ValueError("批准者姓名無效")
            validate_stored_secret(_s)
        if bool(tls_cert) != bool(tls_key):
            raise ValueError("TLS 憑證與私鑰必須同時設定")
        if not is_loopback_host(host) and not tls_cert:
            raise ValueError("審批頁綁定非本機位址時必須設定 TLS 憑證與私鑰（tls_cert、tls_key），拒絕以明文對外提供")
        self.tls = bool(tls_cert)
        self.tls_cert, self.tls_key = tls_cert, tls_key
        self.manager = manager
        self.secret_stored = secret_stored
        self.host = host
        self.port = int(port)
        self.approver_name = approver_name
        # 只有 root 設定明確開啟（trust_access_header）且連線來自本機迴路（cloudflared 通道）
        # 才採信 Cf-Access 標頭作稽核註記；否則忽略，防偽造標頭污染紀錄。
        self.trust_access_header = trust_access_header is True
        # Host 標頭白名單（Tunnel 自訂網域）：本機監聽模式只接受迴路 Host 或此清單，防 DNS Rebinding
        if allowed_web_hosts is not None and (
                not isinstance(allowed_web_hosts, (list, tuple, set))
                or not all(isinstance(h, str) and h.strip() for h in allowed_web_hosts)):
            raise ValueError("allowed_web_hosts 必須是非空字串清單")
        self.allowed_web_hosts = {_normalize_web_host(h) for h in (allowed_web_hosts or [])}
        self.allowed_web_hosts.discard("")
        self._lock = threading.Lock()
        self.commands = queue.Queue()
        self._generation = 0   # 每次輪替或清除加一
        self._sessions = {}  # sid -> (expiry_monotonic, approver)
        self._fails = {}     # ip -> [timestamps]
        self._global_fails = []   # [timestamps] 全域失敗紀錄
        self._server = None
        self._thread = None
        self._conn_sem = threading.BoundedSemaphore(MAX_CONNECTIONS)

    @property
    def url(self):
        host = f"[{self.host}]" if ":" in self.host and not self.host.startswith("[") else self.host
        return f"{'https' if self.tls else 'http'}://{host}:{self.port}/"

    def _prune_fails_locked(self, now):
        # 呼叫端須持有 self._lock：清過期 IP，仍滿載淘汰最舊追蹤者
        for k in list(self._fails):
            fresh = [t for t in self._fails[k] if now - t < AUTH_FAIL_WINDOW]
            if fresh:
                self._fails[k] = fresh
            else:
                del self._fails[k]
        while len(self._fails) >= MAX_TRACKED_IPS:
            self._fails.pop(next(iter(self._fails)), None)

    def _rate_limited(self, ip):
        now = time.monotonic()
        with self._lock:
            self._global_fails = [t for t in self._global_fails if now - t < GLOBAL_AUTH_FAIL_WINDOW]
            if len(self._global_fails) >= GLOBAL_AUTH_FAIL_LIMIT:
                return True
            arr = [t for t in self._fails.get(ip, []) if now - t < AUTH_FAIL_WINDOW]
            if arr:
                self._fails[ip] = arr
            else:
                self._fails.pop(ip, None)
            return len(arr) >= AUTH_FAIL_LIMIT

    def _record_fail(self, ip):
        now = time.monotonic()
        with self._lock:
            if ip not in self._fails:
                self._prune_fails_locked(now)
            arr = [t for t in self._fails.get(ip, []) if now - t < AUTH_FAIL_WINDOW]
            arr.append(now)
            self._fails[ip] = arr
            self._global_fails = [t for t in self._global_fails if now - t < GLOBAL_AUTH_FAIL_WINDOW]
            self._global_fails.append(now)

    def _new_session(self, approver=None, generation=None):
        now = time.monotonic()
        sid = secrets.token_urlsafe(32)
        with self._lock:
            if generation is not None and generation != self._generation:
                return None   # 驗證密鑰期間已輪替或清除：不發工作階段
            self._sessions = {k: v for k, v in self._sessions.items() if now < v[0]}
            while len(self._sessions) >= MAX_SESSIONS:
                oldest = min(self._sessions, key=lambda k: self._sessions[k][0])
                self._sessions.pop(oldest, None)
            self._sessions[sid] = (now + SESSION_TTL, str(approver or self.approver_name))
        return sid

    def submit_command(self, who, cmd, wait=5.0):
        """交給閘門主執行緒執行。逾時仍未開始就取消，避免事後才生效。"""
        job = {"who": who, "cmd": cmd, "out": "", "state": "queued", "done": threading.Event()}
        self.commands.put(job)
        if not job["done"].wait(wait):
            with self._lock:
                if job["state"] == "queued":
                    job["state"] = "cancelled"
                    return (503, "閘門忙碌（可能正在等待批准），指令未執行")
            if not job["done"].wait(wait):
                return (202, "指令執行中，請查看閘門紀錄")
        return (200, job["out"] or "已執行")

    def _identify(self, candidate):
        """以裝置密鑰識別批准者；逐一比對，不洩漏是哪一把錯。"""
        if not isinstance(candidate, str) or not candidate:
            return None
        with self._lock:
            approvers = dict(self.approvers)
        found = None
        for name, stored in approvers.items():
            if verify_secret(candidate, stored):
                found = name
        return found

    def _session_approver(self, cookie_header):
        sid = self._session_id_from_cookie(cookie_header)
        if not sid:
            return None
        now = time.monotonic()
        with self._lock:
            v = self._sessions.get(sid)
            if v and now < v[0]:
                return v[1]
            self._sessions.pop(sid, None)
            return None

    @staticmethod
    def _session_id_from_cookie(cookie_header):
        """輕量提取 aigate_session：限制標頭長度與權杖字元集，不用通用 Cookie 解析器（防超大標頭解析耗盡）。"""
        if not cookie_header or len(cookie_header) > 2048:
            return ""
        for part in cookie_header.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k.strip() == "aigate_session":
                sid = v.strip().strip('"')
                if sid and len(sid) <= 128 and re.fullmatch(r"[A-Za-z0-9_-]+", sid):
                    return sid
                return ""
        return ""

    def _valid_session(self, cookie_header):
        return self._session_approver(cookie_header) is not None

    def _stored_secret(self):
        with self._lock:   # 與 replace_secret 同鎖，原子讀取避免輪替競態
            return self.secret_stored

    def _auth_approver(self, handler):
        """已驗證的批准者姓名（session 或裝置密鑰標頭）；未驗證回 None。"""
        name = self._session_approver(handler.headers.get("Cookie", ""))
        if name:
            return name
        hdr = handler.headers.get("X-Approval-Secret", "")
        return self._identify(hdr) if hdr else None

    def _check_auth(self, handler):
        ip = handler.client_address[0]
        # 有效 Session 先行：全域失敗上限被灌爆時，已登入者不被連帶鎖出
        if self._valid_session(handler.headers.get("Cookie", "")):
            return (True, 200, "")
        if self._rate_limited(ip):
            return (False, 429, "密鑰嘗試過於頻繁，請稍後再試")
        hdr_secret = handler.headers.get("X-Approval-Secret", "")
        if hdr_secret:
            if self._identify(hdr_secret):
                return (True, 200, "")
            self._record_fail(ip)
            return (False, 401, "審批密鑰錯誤")
        return (False, 401, "需要審批密鑰驗證")

    def start(self):
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                self.request.settimeout(5.0)   # 閒置連線 5 秒釋放，防 Keep-Alive 佔用執行緒
                if isinstance(self.request, ssl.SSLSocket):
                    self.request.do_handshake()

            def log_message(self, format, *args):
                pass

            def _send(self, code, body, content_type="text/html; charset=utf-8", extra_headers=None):
                self.close_connection = True   # 每筆回應後關閉，不留長連線
                data = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Connection", "close")
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
                )
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _reject_transfer_encoding(self):
                if "Transfer-Encoding" in self.headers or len(self.path) > 512 or not all(32 <= ord(c) <= 126 for c in self.path):
                    self.close_connection = True
                    self._send(400, "Bad Request", "text/plain; charset=utf-8")
                    return True
                # 本機監聽且無 TLS 時驗 Host 標頭，防 DNS Rebinding 把惡意網域指到 127.0.0.1；
                # Tunnel 自訂網域須列入 approval_web.allowed_hosts 或 public_url，trycloudflare 隨機網域放行
                if is_loopback_host(outer.host) and not outer.tls:
                    host_hdr = _normalize_web_host(self.headers.get("Host", ""))
                    if host_hdr and host_hdr not in ("127.0.0.1", "localhost", "::1") \
                            and host_hdr not in outer.allowed_web_hosts \
                            and not host_hdr.endswith(".trycloudflare.com"):
                        self.close_connection = True
                        self._send(403, "Forbidden Host", "text/plain; charset=utf-8")
                        return True
                return False

            def _read_body(self):
                if "Transfer-Encoding" in self.headers:
                    self.close_connection = True
                    raise ValueError("不允許 Transfer-Encoding 標頭")
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return b""
                if n <= 0 or n > 16384:
                    return b""
                return self.rfile.read(n)

            def do_GET(self):
                if self._reject_transfer_encoding():
                    return
                path = urllib.parse.urlsplit(self.path).path
                if path == "/command":
                    ok, status, msg = outer._check_auth(self)
                    who = outer._auth_approver(self) if ok else None
                    self._send(200, _render_command_page(who)) if who else self._send(401 if ok else status, _render_login_page(msg))
                    return
                if path == "/health":
                    self._send(200, json.dumps({"ok": True}), "application/json; charset=utf-8")
                    return
                if path == "/api/pending":
                    ok, status, msg = outer._check_auth(self)
                    if not ok:
                        self._send(status, json.dumps({"ok": False, "reason": msg}, ensure_ascii=False),
                                   "application/json; charset=utf-8")
                        return
                    self._send(200, json.dumps({"ok": True, "pending": outer.manager.list_pending()}, ensure_ascii=False),
                               "application/json; charset=utf-8")
                    return
                if path == "/":
                    ok, status, _ = outer._check_auth(self)
                    if not ok:
                        self._send(200, _render_login_page())
                        return
                    self._send(200, _render_dashboard(outer.manager.list_pending()))
                    return
                self._send(404, "Not Found", "text/plain; charset=utf-8")

            def do_POST(self):
                if self._reject_transfer_encoding():
                    return
                path = urllib.parse.urlsplit(self.path).path
                ip = self.client_address[0]
                if path in ("/login", "/decide", "/command"):
                    ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
                    if ctype != "application/x-www-form-urlencoded":
                        self._send(415, "Unsupported Media Type", "text/plain; charset=utf-8")
                        return
                raw = self._read_body().decode("utf-8", "replace")
                if path == "/login":
                    if outer._valid_session(self.headers.get("Cookie", "")):
                        self._send(303, "", extra_headers={"Location": "/"})
                        return
                    if outer._rate_limited(ip):
                        self._send(429, _render_login_page("嘗試次數過多，請稍後再試"))
                        return
                    try:
                        form = strict_parse_form(raw)
                    except ValueError:
                        self._send(400, "Bad Request", "text/plain; charset=utf-8")
                        return
                    sec = form.get("secret", "")
                    gen = outer._generation
                    who = outer._identify(sec)
                    sid = outer._new_session(who, gen) if who else None
                    if sid:
                        cookie = f"aigate_session={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}" + ("; Secure" if outer.tls else "")
                        self._send(303, "", extra_headers={"Location": "/", "Set-Cookie": cookie})
                        return
                    outer._record_fail(ip)
                    self._send(401, _render_login_page("審批密鑰錯誤"))
                    return
                if path == "/logout":
                    sid = outer._session_id_from_cookie(self.headers.get("Cookie", ""))
                    if sid:
                        with outer._lock:
                            outer._sessions.pop(sid, None)
                    del_cookie = "aigate_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0" + ("; Secure" if outer.tls else "")
                    self._send(303, "", extra_headers={"Location": "/", "Set-Cookie": del_cookie})
                    return
                if path in ("/command", "/api/command"):
                    ok, status, msg = outer._check_auth(self)
                    who = outer._auth_approver(self) if ok else None
                    if not who:
                        self._send(status if not ok else 401, _render_login_page(msg or "需要審批密鑰驗證"))
                        return
                    if outer._rate_limited(ip):
                        self._send(429, "嘗試次數過多", "text/plain; charset=utf-8")
                        return
                    try:
                        data = json.loads(raw) if path == "/api/command" else strict_parse_form(raw)
                        cmd, sec = str(data.get("cmd", "")).strip(), str(data.get("secret", ""))
                    except (ValueError, AttributeError, RecursionError):
                        self._send(400, "Bad Request", "text/plain; charset=utf-8")
                        return
                    if outer._identify(sec) != who:
                        outer._record_fail(ip)
                        st, out = 403, "裝置密鑰不符，指令未執行"
                    elif not cmd or len(cmd) > 300 or not cmd.isprintable():
                        st, out = 400, "指令格式不符"
                    else:
                        st, out = outer.submit_command(who, cmd)
                    if path == "/api/command":
                        self._send(st, json.dumps({"ok": st == 200, "output": out}, ensure_ascii=False), "application/json; charset=utf-8")
                    else:
                        self._send(st, _render_command_page(who, out))
                    return
                if path in ("/decide", "/api/decide"):
                    ok, status, msg = outer._check_auth(self)
                    if not ok:
                        if path == "/api/decide":
                            self._send(status, json.dumps({"ok": False, "reason": msg}, ensure_ascii=False),
                                       "application/json; charset=utf-8")
                        else:
                            self._send(status, _render_login_page(msg))
                        return
                    if path == "/api/decide":
                        try:
                            data = json.loads(raw)
                        except (ValueError, RecursionError):
                            self._send(400, json.dumps({"ok": False, "reason": "JSON 格式錯誤"}, ensure_ascii=False),
                                       "application/json; charset=utf-8")
                            return
                        if not isinstance(data, dict):
                            self._send(400, json.dumps({"ok": False, "reason": "JSON 必須為物件"}, ensure_ascii=False),
                                       "application/json; charset=utf-8")
                            return
                        def _s(key):
                            v = data.get(key, "")
                            return v if isinstance(v, str) else ""
                        req_id = _s("request_id")
                        token = _s("token")
                        decision = _s("decision")
                        _cf = data.get("confirm", "")
                        confirm = _cf if isinstance(_cf, str) else (
                            str(_cf) if type(_cf) in (int, float) else "")
                    else:
                        try:
                            form = strict_parse_form(raw)
                        except ValueError:
                            self._send(400, "Bad Request", "text/plain; charset=utf-8")
                            return
                        req_id = form.get("request_id", "").strip()
                        token = form.get("token", "").strip()
                        decision = form.get("decision", "").strip()
                        confirm = form.get("confirm", "")
                    raw_email = self.headers.get("Cf-Access-Authenticated-User-Email", "")
                    access_email = raw_email if (outer.trust_access_header and is_loopback_host(ip)) else ""
                    who = outer._auth_approver(self)
                    if not who:   # 驗證後剛好輪替或登出：不得改用預設批准者名義
                        self._send(401, json.dumps({"ok": False, "reason": "需要審批密鑰驗證"}, ensure_ascii=False),
                                   "application/json; charset=utf-8")
                        return
                    st, res_msg = outer.manager.resolve_web(
                        req_id, token, decision, approver=who, confirm=confirm, access_email=access_email
                    )
                    if path == "/api/decide":
                        self._send(st, json.dumps({"ok": st == 200, "reason": res_msg}, ensure_ascii=False),
                                   "application/json; charset=utf-8")
                    else:
                        self._send(st, _render_dashboard(outer.manager.list_pending(), msg=res_msg))
                    return
                self._send(404, "Not Found", "text/plain; charset=utf-8")

        class Server(http.server.ThreadingHTTPServer):
            daemon_threads = True

            def process_request(self, request, client_address):
                if not outer._conn_sem.acquire(blocking=False):
                    request.close()  # 連線已滿：直接關閉，不再開執行緒
                    return
                try:
                    super().process_request(request, client_address)
                except Exception:
                    outer._conn_sem.release()
                    raise

            def handle_error(self, request, client_address):
                pass   # 握手失敗、斷線等不把回溯訊息印到閘門終端機

            def process_request_thread(self, request, client_address):
                try:
                    super().process_request_thread(request, client_address)
                finally:
                    outer._conn_sem.release()

        if ":" in self.host:
            Server.address_family = socket.AF_INET6
        ctx = load_tls_context(self.tls_cert, self.tls_key) if self.tls else None
        self._server = Server((self.host, self.port), Handler)
        if ctx is not None:
            # 握手延到各連線的執行緒並受逾時限制，單一不握手的連線不會卡住整個審批頁
            self._server.socket = ctx.wrap_socket(self._server.socket, server_side=True, do_handshake_on_connect=False)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def replace_secret(self, secret_stored):
        """換上新的審批密鑰，並讓所有既有登入工作階段失效。"""
        validate_stored_secret(secret_stored)
        with self._lock:
            self.secret_stored = secret_stored
            self.approvers = {str(self.approver_name): secret_stored}
            self._generation += 1
            self._sessions.clear()

    def clear_sessions(self):
        with self._lock:
            self._generation += 1
            self._sessions.clear()

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def is_loopback_host(host):
    """只有 localhost 或迴路 IP（127.0.0.0/8、::1）算本機。主機名稱不做 DNS 解析，一律視為非本機。"""
    h = str(host or "").strip().lower()
    if h == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(h.strip("[]"))
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def _open_tls_file(p, private):
    """O_NOFOLLOW 開啟並 fstat 驗證 TLS 檔案，回傳 fd（檢查與載入同一 inode）。"""
    path = Path(p)
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as e:
        raise PermissionError(f"TLS 檔案不存在或是符號連結：{p}") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"TLS 檔案不存在或是符號連結：{p}")
        if os.geteuid() == 0 and st.st_uid != 0:
            raise PermissionError(f"TLS 檔案必須歸 root 所有：{p}")
        mode = st.st_mode & 0o777
        if private and mode & 0o077:
            raise PermissionError(f"TLS 私鑰權限過寬，必須為 0600：{p}")
        if not private and mode & 0o022:
            raise PermissionError(f"TLS 憑證不可讓群組或其他人寫入：{p}")
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_tls_files(cert, key):
    """TLS 憑證須為 root 所有且不可讓他人寫入；私鑰須為 root 專屬（0600）。"""
    for p, private in ((cert, False), (key, True)):
        os.close(_open_tls_file(p, private))


def load_tls_context(cert, key):
    """驗證並載入 TLS：Linux 以 /proc/self/fd 載入已驗證的同一 inode，消除換檔競態。"""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    fds = []
    try:
        paths = []
        for p, private in ((cert, False), (key, True)):
            fd = _open_tls_file(p, private)
            fds.append(fd)
            proc = f"/proc/self/fd/{fd}"
            paths.append(proc if os.path.exists(proc) else str(p))
        ctx.load_cert_chain(certfile=paths[0], keyfile=paths[1])
        return ctx
    finally:
        for fd in fds:
            os.close(fd)
