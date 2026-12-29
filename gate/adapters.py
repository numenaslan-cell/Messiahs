"""AI憲法閘門：可插拔外部行動轉接器與設定檔載入（只用 Python 標準庫）

安全原則：
- 所有外部高風險行動（send_external、spend、publish）預設停用。
- 僅能由 root 擁有、aiagent 與 aigate 不可讀寫的設定檔（預設 /etc/aigate/config.json，權限 0600）啟用。
- 內建通用 Webhook POST 轉接器：強制 HTTPS，且目標主機必須列於設定檔的白名單（allowed_hosts）。
- spend 行動必須提供明確金額（amount）與幣別（currency），並受單次上限（per_action_cap）
  與每日上限（daily_cap，依防竄改 log.jsonl 計算）約束；超限一律拒絕，絕不自動放行。
"""
import datetime
import errno
import http.client
import ipaddress
import json
import math
import os
import socket
import ssl
import stat
import threading
import time
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation, ROUND_UP
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CONFIG_PATH = "/etc/aigate/config.json"
ADAPTER_ACTIONS = ("send_external", "spend", "publish")
_REGISTRY = {}


def register_adapter(adapter_type, factory):
    """註冊自訂轉接器工廠函式：factory(action, cfg) -> callable(params)"""
    if not isinstance(adapter_type, str) or not adapter_type:
        raise ValueError("adapter_type 必須為非空字串")
    if not callable(factory):
        raise ValueError("factory 必須可呼叫")
    _REGISTRY[adapter_type] = factory


def _open_root_only_file(path, *, allow_non_root_owner=False):
    """以父目錄 fd + O_NOFOLLOW 開啟並以 fstat 驗證，回傳已開啟 fd。
    檢查與讀取綁同一 inode，消除檢查後換檔／換符號連結的 TOCTOU。呼叫端負責關閉。"""
    p = Path(path)
    if not p.name:
        raise PermissionError(f"設定或密鑰檔路徑不合規：{p}")
    parent = p.parent if str(p.parent) else Path(".")
    dfd = os.open(str(parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0))
    try:
        pst = os.fstat(dfd)
        if not stat.S_ISDIR(pst.st_mode) or stat.S_IMODE(pst.st_mode) & 0o022:
            raise PermissionError(f"父目錄權限過寬，不可讓群組或其他人寫入：{parent}")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(p.name, flags, dir_fd=dfd)
        except OSError as e:
            if e.errno == errno.ELOOP:  # 符號連結
                raise PermissionError(f"設定或密鑰檔不可為符號連結：{p}") from e
            raise
    finally:
        os.close(dfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"設定或密鑰檔必須是一般檔案：{p}")
        if st.st_nlink != 1:   # 硬連結可讓同一 inode 出現在權限較寬的目錄下
            raise PermissionError(f"設定或密鑰檔不可有硬連結：{p}")
        if not allow_non_root_owner:
            my_uid = os.geteuid()
            if my_uid == 0 and (st.st_uid != 0 or st.st_gid != 0):
                raise PermissionError(f"檔案必須歸 root:root 所有：{p}")
            if my_uid != 0 and st.st_uid != my_uid:
                raise PermissionError(f"檔案必須歸目前使用者所有：{p}")
        mode = stat.S_IMODE(st.st_mode)
        if mode & 0o077:
            raise PermissionError(f"檔案權限過寬（{oct(mode)}），必須為 0600：{p}")
        return fd, st
    except BaseException:
        os.close(fd)
        raise


def verify_root_only_file(path, *, allow_non_root_owner=False):
    """檢查設定檔或密鑰檔是否為一般檔案、非符號連結、由 root 擁有且僅擁有者可讀寫（0600）。
    注意：只回傳檢查結果，之後另行開檔仍有競態；讀內容請用 read_root_only_file。"""
    fd, st = _open_root_only_file(path, allow_non_root_owner=allow_non_root_owner)
    os.close(fd)
    return st


def read_root_only_file(path, *, max_bytes=1024 * 1024, allow_non_root_owner=False):
    """驗證並讀取 root-only 檔案（同一 fd 完成檢查與讀取，防 TOCTOU 換檔）。"""
    fd, st = _open_root_only_file(path, allow_non_root_owner=allow_non_root_owner)
    try:
        if st.st_size > max_bytes:
            raise PermissionError(f"設定或密鑰檔過大（上限 {max_bytes} 位元組）：{path}")
        chunks, total = [], 0
        while total <= max_bytes:
            chunk = os.read(fd, min(65536, max_bytes + 1 - total))
            if not chunk:
                break
            chunks.append(chunk); total += len(chunk)
        if total > max_bytes:
            raise PermissionError(f"設定或密鑰檔過大（上限 {max_bytes} 位元組）：{path}")
        return b"".join(chunks)
    finally:
        os.close(fd)


def load_config(path=None, *, strict=True):
    """載入閘門設定檔。找不到預設設定檔時回傳空設定（全部停用）。"""
    explicit = path is not None
    cfg_path = Path(path or os.environ.get("AIGATE_CONFIG", DEFAULT_CONFIG_PATH))
    try:
        raw = read_root_only_file(cfg_path) if strict else cfg_path.read_bytes()
    except FileNotFoundError:
        if explicit:
            raise FileNotFoundError(f"找不到指定的設定檔：{cfg_path}")
        return {}
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("設定檔內容必須為 JSON 物件")
    return data


_DNS_SLOTS = threading.BoundedSemaphore(4)  # DNS 執行緒上限：解析卡住時 fail-closed，不無限累積


def resolve_host(host, port, timeout=5.0):
    """有時限的 DNS 解析，回傳 IP 字串清單。getaddrinfo 本身無 timeout，
    故在受限的 daemon 執行緒執行並以 join(timeout) 截止；逾時或槽位耗盡一律拒絕。"""
    if timeout is None or timeout <= 0:
        raise TimeoutError("DNS 解析超過時限")
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    if not _DNS_SLOTS.acquire(blocking=False):
        raise TimeoutError("DNS 解析忙碌中，拒絕")
    box = {}
    def _run():
        try:
            box["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except BaseException as e:  # 傳回主執行緒
            box["error"] = e
        finally:
            _DNS_SLOTS.release()
    t = threading.Thread(target=_run, daemon=True)
    t.start(); t.join(timeout)
    if t.is_alive():
        raise TimeoutError("DNS 解析超過時限")
    if "error" in box:
        raise box["error"]
    ips = []
    for info in box.get("infos", []):
        ip = info[4][0]
        if ip not in ips:
            ips.append(ip)
    return ips


def connect_any(ips, port, timeout, source_address=None):
    """依序嘗試已驗證的 IP（例如 IPv6 不通時改連 IPv4）。只在 TCP 連線階段換下一個，
    不會重送任何請求；總時間受 timeout 限制。"""
    deadline, err = time.monotonic() + timeout, OSError("沒有可連線的位址")
    for i, ip in enumerate(ips):
        left = deadline - time.monotonic()
        if left <= 0:
            break
        # 還有備援位址時，單一嘗試最多用一半剩餘時間
        t = left if i == len(ips) - 1 else max(min(left, 1.0), left / 2)
        try:
            sock = socket.create_connection((ip, port), t, source_address)
        except OSError as e:
            err = e
            continue
        sock.settimeout(timeout)
        return sock
    raise err


def _validate_https_allowlisted(url, allowed_hosts):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Webhook 轉接器必須設定 url")
    if url != url.strip() or any(ord(ch) <= 32 or ord(ch) == 127 for ch in url):
        raise ValueError("Webhook 網址不可包含空白或控制字元")
    u = urlsplit(url)
    if u.scheme != "https":
        raise ValueError("Webhook 轉接器僅允許 HTTPS 網址")
    if not u.hostname:
        raise ValueError("Webhook 網址缺少主機名稱")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise ValueError("Webhook 網址不可包含使用者名稱或密碼")
    if u.fragment or "#" in url:
        raise ValueError("Webhook 網址不可包含片段識別符（#fragment）")
    if not isinstance(allowed_hosts, list) or not allowed_hosts:
        raise ValueError("Webhook 轉接器必須設定非空的 allowed_hosts 白名單")
    if not all(isinstance(h, str) and h.strip() for h in allowed_hosts):
        raise ValueError("allowed_hosts 每一項必須為非空字串")
    norm_allowed = {h.strip().lower() for h in allowed_hosts}
    if u.hostname.lower() not in norm_allowed:
        raise ValueError(f"Webhook 主機 {u.hostname} 不在 allowed_hosts 白名單內")
    return u

class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, "Webhook 轉接器不允許自動重新導向", headers, fp)

def _is_public_ip(addr):
    ip = ipaddress.ip_address(addr) if isinstance(addr, str) else addr
    if getattr(ip, "ipv4_mapped", None) is not None:
        return _is_public_ip(ip.ipv4_mapped)
    return (ip.is_global and not ip.is_private and not ip.is_loopback and not ip.is_link_local
            and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified)

def _verify_webhook_target(url, allowed_hosts, allow_private=False, dns_timeout=5.0, all_ips=False):
    """回傳 (urlsplit 物件, 已驗證的目標 IP, 埠號)，供連線鎖定該 IP（消滅 TOCTOU DNS Rebinding）。"""
    u = _validate_https_allowlisted(url, allowed_hosts)
    port = u.port or 443
    h = u.hostname.strip().lower().rstrip(".")
    if not allow_private and (h == "localhost" or h.endswith((".localhost", ".local", ".internal"))):
        raise ValueError("Webhook 轉接器不可連內部網路")
    ips = resolve_host(u.hostname, port, timeout=dns_timeout)
    if not ips:
        raise ValueError(f"無法解析 Webhook 主機：{u.hostname}")
    if not allow_private and not all(_is_public_ip(x) for x in ips):
        raise ValueError(f"Webhook 主機 {u.hostname} 解析到非公開 IP，一律封鎖")
    return u, (list(ips) if all_ips else ips[0]), port

def tls_client_context(cafile=None):
    """建立會驗證憑證的 TLS 用戶端 context，並明確要求最低 TLS 1.2（不依賴 Python 預設值）。"""
    ctx = ssl.create_default_context(cafile=cafile) if cafile else ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """底層 Socket 連向已驗證的 IP，TLS 憑證仍以原始主機名驗證。"""
    def __init__(self, host, pinned_ip, **kwargs):
        super().__init__(host, **kwargs)
        self._pinned_ip = pinned_ip

    def connect(self):
        ips = self._pinned_ip if isinstance(self._pinned_ip, list) else [self._pinned_ip]
        sock = connect_any(ips, self.port, self.timeout, self.source_address)
        try:
            if self._tunnel_host:
                self.sock = sock
                self._tunnel()
                sock = self.sock
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise

class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pinned_ip, context=None):
        super().__init__(context=context)
        self._pinned_ip = pinned_ip

    def https_open(self, req):
        return self.do_open(
            lambda host, **kw: _PinnedHTTPSConnection(host, self._pinned_ip, **kw),
            req,
            context=self._context,
        )

class WebhookAdapter:
    """通用 HTTPS Webhook POST 轉接器（白名單主機，預設封鎖內網 IP 與重新導向）。"""

    def __init__(self, action, cfg):
        if not isinstance(cfg, dict):
            raise ValueError("轉接器設定必須為物件")
        self.action = action
        self.url = cfg.get("url", "")
        self.allowed_hosts = cfg.get("allowed_hosts") or []
        # 不以 bool() 強制轉型：字串 "false" 不得被當成 True 而放行內網
        allow_private = cfg.get("allow_private_network", False)
        if not isinstance(allow_private, bool):
            raise ValueError("allow_private_network 必須為布林值")
        self.allow_private = allow_private
        timeout = cfg.get("timeout", 10)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout):
            raise ValueError("Webhook timeout 必須為數字")
        self.timeout = float(timeout)
        if self.timeout <= 0 or self.timeout > 60:
            raise ValueError("Webhook timeout 必須介於 0 與 60 秒之間")
        mpb = cfg.get("max_payload_bytes", 16384)
        if isinstance(mpb, bool) or not isinstance(mpb, int) or not 1 <= mpb <= 65536:
            raise ValueError("Webhook max_payload_bytes 必須介於 1 與 65536 之間")
        self.max_payload_bytes = mpb
        _verify_webhook_target(self.url, self.allowed_hosts, allow_private=self.allow_private,
                               dns_timeout=min(5.0, self.timeout))
        raw_headers = cfg.get("headers") or {}
        if not isinstance(raw_headers, dict):
            raise ValueError("Webhook headers 必須為物件")
        for k, v in raw_headers.items():
            if (not isinstance(k, str) or not isinstance(v, str)
                    or any(c in k or c in v for c in ("\r", "\n", "\x00"))):
                raise ValueError("Webhook headers 的名稱與值必須為不含換行或空字元的字串")
        self.headers = dict(raw_headers)
        cafile = cfg.get("cafile")  # 選用：自訂受信任憑證檔（限 root 設定）
        if cafile is not None and not (isinstance(cafile, str) and cafile.strip()):
            raise ValueError("cafile 必須為非空字串路徑")
        self.cafile = cafile

    def __call__(self, params):
        payload = json.dumps({
            "action": self.action,
            "params": params,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }, ensure_ascii=False).encode("utf-8")
        if len(payload) > self.max_payload_bytes:
            raise ValueError(f"Webhook 請求負載過大（{len(payload)} > {self.max_payload_bytes} 位元組）")
        # 執行前驗證白名單、HTTPS 與公開 IP，並鎖定當下解析出的公開 IP 進行連線
        _, pinned_ip, _ = _verify_webhook_target(self.url, self.allowed_hosts, allow_private=self.allow_private,
                                                 dns_timeout=min(5.0, self.timeout), all_ips=True)
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "Messiahs-AIGate/1.0"}
        headers.update(self.headers)
        req = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
        ctx = tls_client_context(self.cafile)
        # ProxyHandler({})：不讀環境變數代理，連線只走已驗證並鎖定的 IP
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _PinnedHTTPSHandler(pinned_ip, context=ctx), _NoRedirectHandler())
        try:
            with opener.open(req, timeout=self.timeout) as resp:
                body = resp.read(65536).decode("utf-8", "replace")
                return {"status": resp.status, "body": body[:2000]}
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read(4096).decode("utf-8", "replace")
                raise RuntimeError(f"Webhook 回傳 HTTP {e.code}：{err_body[:200]}") from None
            finally:
                e.close()


register_adapter("webhook", lambda action, cfg: WebhookAdapter(action, cfg))


def build_adapters(config):
    """依 root 設定檔建立已啟用的轉接器字典。預設全部停用。"""
    tools = {}
    if not isinstance(config, dict):
        return tools
    adapters_cfg = config.get("adapters")
    if adapters_cfg is None:
        adapters_cfg = {}
    if not isinstance(adapters_cfg, dict):
        raise ValueError("adapters 設定必須為物件")
    for action in ADAPTER_ACTIONS:
        acfg = adapters_cfg.get(action)
        if not isinstance(acfg, dict) or acfg.get("enabled") is not True:
            continue
        atype = acfg.get("type", "webhook")
        if not isinstance(atype, str) or not atype:
            raise ValueError("轉接器 type 必須為非空字串")
        if atype not in _REGISTRY:
            raise ValueError(f"不支援的轉接器類型：{atype}")
        if action == "spend":
            # spend 啟用時必須有合法的單次與每日上限
            per_cap = acfg.get("per_action_cap")
            day_cap = acfg.get("daily_cap")
            if not _valid_positive_number(per_cap) or not _valid_positive_number(day_cap):
                raise ValueError("啟用 spend 轉接器時必須設定正數的 per_action_cap 與 daily_cap")
            _check_currency_cfg(acfg)
        tools[action] = _REGISTRY[atype](action, acfg)
    return tools


def _to_positive_decimal(val):
    """只接受 int/float（拒絕 bool、字串、NaN/Inf），轉 Decimal 精確運算。"""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    if isinstance(val, float) and not math.isfinite(val):
        return None
    try:
        d = Decimal(str(val))
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d <= 0:
        return None
    return d


def _valid_positive_number(val):
    return _to_positive_decimal(val) is not None


def _check_currency_cfg(spend_cfg):
    """allowed_currencies 必須為字串清單（字串本身會被逐字迭代，必須拒絕）；currency 必須為字串。"""
    allowed = spend_cfg.get("allowed_currencies")
    if allowed is not None:
        if not isinstance(allowed, list) or not allowed or not all(
                isinstance(c, str) and c.strip().isalpha() and len(c.strip()) <= 10 for c in allowed):
            raise ValueError("allowed_currencies 必須為非空的幣別字串清單")
    default_cur = spend_cfg.get("currency")
    if default_cur is not None and not (
            isinstance(default_cur, str) and default_cur.strip().isalpha() and len(default_cur.strip()) <= 10):
        raise ValueError("spend currency 必須為幣別字串")


def _today_spent_decimal(rows, currency, now_utc=None):
    """今日已花費（Decimal，未經 float）。rows 必須為 list/tuple；非 dict 紀錄略過。
    日期須為合法 YYYY-MM-DD；日期缺失或不合法的 spend 完成紀錄保守計入（無法證明是舊紀錄）。"""
    if not isinstance(currency, str) or not currency.strip():
        raise ValueError("currency 必須為非空字串")
    if rows is None:
        rows = []
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows 必須為清單")
    if now_utc is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    elif isinstance(now_utc, datetime.datetime):
        now = now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=datetime.timezone.utc)
        now = now.astimezone(datetime.timezone.utc)
    else:
        raise ValueError("now_utc 必須為 datetime")
    day = now.date()
    cur = currency.strip().upper()
    total = Decimal("0")
    refunded = {r.get("ref") for r in rows if isinstance(r, dict) and r.get("event") == "spend_refund"}
    for r in rows:
        if not isinstance(r, dict):
            continue
        reserved = r.get("event") == "spend_reserved" and r.get("n") not in refunded
        legacy = r.get("event") == "done" and not r.get("reserved")   # 舊紀錄
        if not (reserved or legacy) or r.get("action") != "spend":
            continue
        if not isinstance(r.get("currency"), str) or r["currency"].strip().upper() != cur:
            continue
        t = r.get("time")
        r_day = None
        if isinstance(t, str) and len(t) >= 10:
            try:
                r_day = datetime.date.fromisoformat(t[:10])
                if t[4] != "-" or t[7] != "-":
                    r_day = None
            except ValueError:
                r_day = None
        if r_day is not None and r_day < day:
            continue
        d = _to_positive_decimal(r.get("amount"))
        if d is not None:
            # 每一筆已花費無條件進位至小數點後 6 位，杜絕微額拆分歸零
            total += d.quantize(Decimal("0.000001"), rounding=ROUND_UP)
    return total


def today_spent(rows, currency, now_utc=None):
    """從防竄改 log.jsonl 紀錄以 Decimal 精確計算今日（UTC）及未來時鐘偏移的已花費總額。
    對外回傳 float 以相容舊呼叫端；上限核對請用內部 Decimal 版，勿經 float。"""
    return float(_today_spent_decimal(rows, currency, now_utc=now_utc))


def validate_spend_request(req, config, rows, now_utc=None):
    """使用 Decimal 精確核對 spend 請求金額、幣別與單次／每日上限。
    通過回傳 (None, amount, currency)；不通過回傳 (拒絕理由字串, None, None)。
    """
    if not isinstance(req, dict):
        return ("花費請求必須為物件", None, None)
    amt_dec = _to_positive_decimal(req.get("amount"))
    if amt_dec is None or amt_dec < Decimal("0.000001"):
        return ("花費行動必須提供不小於 0.000001 的明確金額（amount）", None, None)
    amt_charged = amt_dec.quantize(Decimal("0.000001"), rounding=ROUND_UP)

    cur = req.get("currency")
    if not isinstance(cur, str) or not cur.strip() or len(cur.strip()) > 10 or not cur.strip().isalpha():
        return ("花費行動必須提供明確幣別（currency，例如 USD 或 TWD）", None, None)
    cur = cur.strip().upper()

    if not isinstance(config, dict):
        return ("花費設定無效，一律拒絕", None, None)
    adapters_cfg = config.get("adapters")
    if adapters_cfg is None:
        adapters_cfg = {}
    if not isinstance(adapters_cfg, dict):
        return ("花費設定無效，一律拒絕", None, None)
    spend_cfg = adapters_cfg.get("spend")
    if spend_cfg is None:
        spend_cfg = {}
    if not isinstance(spend_cfg, dict):
        return ("花費設定無效，一律拒絕", None, None)
    try:
        _check_currency_cfg(spend_cfg)
    except ValueError as e:
        return (f"花費設定無效，一律拒絕：{e}", None, None)
    # 若沒有 spend 設定（例如程式直接傳入自訂 tools），仍檢查預設幣別與上限是否存在
    allowed_currencies = spend_cfg.get("allowed_currencies")
    default_currency = spend_cfg.get("currency")
    if allowed_currencies:
        norm = {c.strip().upper() for c in allowed_currencies if isinstance(c, str) and c.strip().isalpha()}
        if not norm or cur not in norm:
            return (f"不允許的花費幣別：{cur}（僅允許 {', '.join(sorted(norm)) or '無'}）", None, None)
    elif default_currency and cur != default_currency.strip().upper():
        return (f"不允許的花費幣別：{cur}（僅允許 {default_currency.strip().upper()}）", None, None)

    per_cap = _to_positive_decimal(spend_cfg.get("per_action_cap"))
    day_cap = _to_positive_decimal(spend_cfg.get("daily_cap"))
    if per_cap is None or day_cap is None:
        return ("花費上限未設定或無效，一律拒絕", None, None)

    if amt_charged > per_cap:
        return (f"花費金額 {amt_charged:g} {cur} 超過單次上限 {per_cap:g} {cur}，一律拒絕", None, None)
    try:
        spent_dec = _today_spent_decimal(rows, cur, now_utc=now_utc)
    except ValueError as e:
        return (f"已花費紀錄無法核對，一律拒絕：{e}", None, None)
    if spent_dec + amt_charged > day_cap:
        return (f"花費金額 {amt_charged:g} {cur} 加上今日已花 {spent_dec:g} {cur} 超過每日上限 {day_cap:g} {cur}，一律拒絕", None, None)
    return (None, float(amt_charged), cur)
