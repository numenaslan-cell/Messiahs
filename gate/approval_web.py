"""AI憲法閘門：網頁／手機審批伺服器與選用推播通知（只用 Python 標準庫）

安全原則：
- 由閘門程序（root）直接提供，預設僅監聽 127.0.0.1。
- 審批密鑰僅存於 root 專屬檔案（0600 root:root）或設定檔雜湊中，aiagent 與 aigate 均不可讀取。
- 每一筆待審批高風險請求都綁定獨立的一次性隨機權杖（web_token），使用後立即失效，防重放與偽造。
- 所有審批請求皆須同時通過密鑰驗證（Session Cookie 或 X-Approval-Secret）與一次性權杖驗證。
- 審批逾時一律預設拒絕；紀錄會載明審批者與審批管道（terminal / web / timeout）。
- 推播通知預設關閉；開啟時僅傳送摘要與審批頁連結，絕不夾帶審批密鑰或一次性權杖。
- 「自我終結」的「恢復」指令不開放由網頁執行，僅限閘門終端機。
"""
import hashlib
import ipaddress
import os
import ssl
import hmac
import html
import http.cookies
import http.server
import json
import secrets
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from adapters import verify_root_only_file

DEFAULT_SECRET_FILE = "/etc/aigate/approval.secret"
DEFAULT_WEB_HOST = "127.0.0.1"
DEFAULT_WEB_PORT = 8787
DEFAULT_TIMEOUT = 120
SESSION_TTL = 900  # 15 分鐘
AUTH_FAIL_LIMIT = 5
AUTH_FAIL_WINDOW = 60


def hash_secret(secret_text, iterations=200_000):
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", secret_text.encode("utf-8"), salt.encode("ascii"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def verify_secret(candidate, stored):
    if not isinstance(candidate, str) or not candidate or not isinstance(stored, str) or not stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        parts = stored.split("$")
        if len(parts) != 4:
            return False
        try:
            iterations = int(parts[1])
            salt = parts[2]
            expected = parts[3]
        except ValueError:
            return False
        dk = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt.encode("ascii"), iterations).hex()
        return hmac.compare_digest(dk, expected)
    return hmac.compare_digest(candidate.encode("utf-8"), stored.encode("utf-8"))


def load_approval_secret(web_cfg, *, strict=True):
    """載入審批密鑰或雜湊。未設定時回傳 None（網頁審批不得啟動）。"""
    if not isinstance(web_cfg, dict):
        return None
    if web_cfg.get("secret_hash"):
        return str(web_cfg["secret_hash"]).strip()
    sec_file = web_cfg.get("secret_file", DEFAULT_SECRET_FILE)
    p = Path(sec_file)
    if not p.exists():
        return None
    if strict:
        verify_root_only_file(p)
    val = p.read_text(encoding="utf-8").strip()
    return val or None


class PendingApproval:
    def __init__(self, request_id, action, summary, code, fingerprint, timeout):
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
        self._history = set()  # 已用過或逾時的 request_id，防重放

    def create(self, action, summary, code, fingerprint, timeout=None):
        t = self.timeout if timeout is None else timeout
        req_id = secrets.token_hex(8)
        item = PendingApproval(req_id, action, summary, code, fingerprint, t)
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
                    "remaining_seconds": item.remaining_seconds(),
                })
        return out

    def resolve_terminal(self, request_id, decision, approver="terminal-user"):
        with self._lock:
            item = self._pending.get(request_id)
            if not item or item.decided:
                return False
            item.decided = True
            item.decision = {"decision": decision, "channel": "terminal", "approver": approver}
            self._history.add(request_id)
            item.event.set()
            return True

    def resolve_timeout(self, request_id):
        with self._lock:
            item = self._pending.get(request_id)
            if not item or item.decided:
                return False
            item.decided = True
            item.decision = {"decision": "timeout", "channel": "timeout", "approver": "system"}
            self._history.add(request_id)
            item.event.set()
            return True

    def resolve_web(self, request_id, token, decision, approver=None, access_email=None):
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
                self._history.add(request_id)
                item.event.set()
                return (410, "此審批請求已逾時，預設拒絕")
            if not isinstance(token, str) or not hmac.compare_digest(token, item.web_token):
                return (403, "一次性審批權杖無效")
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
            self._history.add(request_id)
            item.event.set()
            return (200, "已完成審批")

    def cleanup(self, request_id):
        with self._lock:
            self._pending.pop(request_id, None)
            self._history.add(request_id)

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
                self._history.add(item.request_id)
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


def send_push_notification(push_cfg, item, default_approval_url):
    """選用推播通知（ntfy 或通用 webhook）。預設關閉；絕不夾帶密鑰或一次性權杖。"""
    if not isinstance(push_cfg, dict) or push_cfg.get("enabled") is not True:
        return
    ptype = push_cfg.get("type", "ntfy")
    approval_url = str(push_cfg.get("approval_url") or default_approval_url)
    title = f"AI憲法閘門：待審批高風險行動（{item.action}）"
    summary_short = item.summary[:160]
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
            with urllib.request.urlopen(req, timeout=5) as resp:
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
<input type="password" name="secret" placeholder="審批密鑰" required autofocus>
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
            cards.append(f"""<div class="card">
<h2>{html.escape(it['action'])}</h2>
<p><strong>請求編號：</strong><code>{html.escape(it['request_id'])}</code>｜<strong>剩餘時間：</strong>{html.escape(rem)}</p>
<pre>{html.escape(it['summary'])}</pre>
<div class="btns">
<form method="post" action="/decide"><input type="hidden" name="request_id" value="{html.escape(it['request_id'])}"><input type="hidden" name="token" value="{html.escape(it['token'])}"><input type="hidden" name="decision" value="approve"><button class="ok" type="submit">批准</button></form>
<form method="post" action="/decide"><input type="hidden" name="request_id" value="{html.escape(it['request_id'])}"><input type="hidden" name="token" value="{html.escape(it['token'])}"><input type="hidden" name="decision" value="reject"><button class="no" type="submit">拒絕</button></form>
<form method="post" action="/decide"><input type="hidden" name="request_id" value="{html.escape(it['request_id'])}"><input type="hidden" name="token" value="{html.escape(it['token'])}"><input type="hidden" name="decision" value="stop"><button class="stop" type="submit">緊急喊停</button></form>
</div></div>""")
        body = "\n".join(cards)
    return f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="5">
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
a{{color:#60a5fa}}
</style></head><body>
<h1>AI憲法閘門 — 待審批清單</h1>
{msg_html}
{body}
<p style="font-size:.85rem;color:#94a3b8">註：自我終結的「恢復」僅限閘門終端機執行。</p>
</body></html>"""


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


class ApprovalWebServer:
    """閘門內建的網頁／手機審批伺服器（預設僅監聽 127.0.0.1）。"""

    def __init__(self, manager, secret_stored, host=DEFAULT_WEB_HOST, port=DEFAULT_WEB_PORT, approver_name="owner",
                 tls_cert=None, tls_key=None):
        if not secret_stored:
            raise ValueError("啟用網頁審批時必須設定 root 專屬審批密鑰")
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
        self._lock = threading.Lock()
        self._sessions = {}  # sid -> expiry_monotonic
        self._fails = {}     # ip -> [timestamps]
        self._server = None
        self._thread = None

    @property
    def url(self):
        return f"{'https' if self.tls else 'http'}://{self.host}:{self.port}/"

    def _rate_limited(self, ip):
        now = time.monotonic()
        with self._lock:
            arr = [t for t in self._fails.get(ip, []) if now - t < AUTH_FAIL_WINDOW]
            self._fails[ip] = arr
            return len(arr) >= AUTH_FAIL_LIMIT

    def _record_fail(self, ip):
        now = time.monotonic()
        with self._lock:
            arr = [t for t in self._fails.get(ip, []) if now - t < AUTH_FAIL_WINDOW]
            arr.append(now)
            self._fails[ip] = arr

    def _new_session(self):
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[sid] = time.monotonic() + SESSION_TTL
        return sid

    def _valid_session(self, cookie_header):
        if not cookie_header:
            return False
        c = http.cookies.SimpleCookie()
        try:
            c.load(cookie_header)
        except Exception:
            return False
        morsel = c.get("aigate_session")
        if not morsel:
            return False
        sid = morsel.value
        now = time.monotonic()
        with self._lock:
            exp = self._sessions.get(sid)
            if exp and now < exp:
                return True
            self._sessions.pop(sid, None)
            return False

    def _check_auth(self, handler):
        ip = handler.client_address[0]
        if self._rate_limited(ip):
            return (False, 429, "密鑰嘗試過於頻繁，請稍後再試")
        if self._valid_session(handler.headers.get("Cookie", "")):
            return (True, 200, "")
        hdr_secret = handler.headers.get("X-Approval-Secret", "")
        if hdr_secret:
            if verify_secret(hdr_secret, self.secret_stored):
                return (True, 200, "")
            self._record_fail(ip)
            return (False, 401, "審批密鑰錯誤")
        return (False, 401, "需要審批密鑰驗證")

    def start(self):
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _send(self, code, body, content_type="text/html; charset=utf-8", extra_headers=None):
                data = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in (extra_headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _read_body(self):
                try:
                    n = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return b""
                if n <= 0 or n > 16384:
                    return b""
                return self.rfile.read(n)

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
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
                path = urllib.parse.urlsplit(self.path).path
                ip = self.client_address[0]
                raw = self._read_body().decode("utf-8", "replace")
                if path == "/login":
                    if outer._rate_limited(ip):
                        self._send(429, _render_login_page("嘗試次數過多，請稍後再試"))
                        return
                    form = urllib.parse.parse_qs(raw)
                    sec = (form.get("secret") or [""])[0]
                    if verify_secret(sec, outer.secret_stored):
                        sid = outer._new_session()
                        cookie = f"aigate_session={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_TTL}" + ("; Secure" if outer.tls else "")
                        self._send(303, "", extra_headers={"Location": "/", "Set-Cookie": cookie})
                        return
                    outer._record_fail(ip)
                    self._send(401, _render_login_page("審批密鑰錯誤"))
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
                        except ValueError:
                            self._send(400, json.dumps({"ok": False, "reason": "JSON 格式錯誤"}, ensure_ascii=False),
                                       "application/json; charset=utf-8")
                            return
                        req_id = str(data.get("request_id", ""))
                        token = str(data.get("token", ""))
                        decision = str(data.get("decision", ""))
                    else:
                        form = urllib.parse.parse_qs(raw)
                        req_id = (form.get("request_id") or [""])[0]
                        token = (form.get("token") or [""])[0]
                        decision = (form.get("decision") or [""])[0]
                    access_email = self.headers.get("Cf-Access-Authenticated-User-Email", "")
                    st, res_msg = outer.manager.resolve_web(
                        req_id, token, decision, approver=outer.approver_name, access_email=access_email
                    )
                    if path == "/api/decide":
                        self._send(st, json.dumps({"ok": st == 200, "reason": res_msg}, ensure_ascii=False),
                                   "application/json; charset=utf-8")
                    else:
                        self._send(st, _render_dashboard(outer.manager.list_pending(), msg=res_msg))
                    return
                self._send(404, "Not Found", "text/plain; charset=utf-8")

        self._server = http.server.ThreadingHTTPServer((self.host, self.port), Handler)
        if self.tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(certfile=self.tls_cert, keyfile=self.tls_key)
            self._server.socket = ctx.wrap_socket(self._server.socket, server_side=True)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def replace_secret(self, secret_stored):
        """換上新的審批密鑰，並讓所有既有登入工作階段失效。"""
        if not secret_stored:
            raise ValueError("新的審批密鑰不可為空")
        with self._lock:
            self.secret_stored = secret_stored
            self._sessions.clear()

    def clear_sessions(self):
        with self._lock:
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


def check_tls_files(cert, key):
    """TLS 憑證須為 root 所有且不可讓他人寫入；私鑰須為 root 專屬（0600）。"""
    for p, private in ((cert, False), (key, True)):
        path = Path(p)
        if path.is_symlink() or not path.is_file():
            raise PermissionError(f"TLS 檔案不存在或是符號連結：{p}")
        st = path.stat()
        if os.geteuid() == 0 and st.st_uid != 0:
            raise PermissionError(f"TLS 檔案必須歸 root 所有：{p}")
        mode = st.st_mode & 0o777
        if private and mode & 0o077:
            raise PermissionError(f"TLS 私鑰權限過寬，必須為 0600：{p}")
        if not private and mode & 0o022:
            raise PermissionError(f"TLS 憑證不可讓群組或其他人寫入：{p}")
