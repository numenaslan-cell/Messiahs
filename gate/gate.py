"""AI憲法閘門 v2（Linux/macOS，Python 3.9+）

用戶用自己的系統帳號啟動：  python3 gate.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock [--config /etc/aigate/config.json]
AI 用另一個帳號，只能連 socket 送一行 JSON：
  {"action":"delete","path":"a.txt"}
  {"action":"read_private","path":"b.txt"}
  {"action":"claim","text":"...","sources":["https://..."],"quote":"網頁原句(至少10字)"}   或 "unverified": true
必要部署條件：AI 帳號對受保護資料夾、紀錄資料夾、本檔案、設定檔與審批密鑰都沒有讀寫權限。
做不到這點，本閘門就只是自律。
"""
import base64, hashlib, hmac, html, http.client, ipaddress, json, os, pwd, re, secrets, select, socket, ssl, stat, struct, sys, tempfile, time, unicodedata
from urllib.parse import urljoin, urlsplit, unquote
from datetime import datetime, timedelta, timezone
from pathlib import Path

from adapters import connect_any, load_config, read_root_only_file, resolve_host
import contextlib
import io
import recert
import appendix6
from approval_web import (
    ApprovalManager,
    CONFUSABLE_WARNING,
    ApprovalWebServer,
    DEFAULT_TIMEOUT,
    DEFAULT_WEB_HOST,
    DEFAULT_WEB_PORT,
    check_tls_files,
    confirm_matches,
    confirm_text,
    display_text,
    has_confusable,
    load_approval_secret,
    load_approvers,
    send_push_notification,
)

HIGH_RISK = {"read_private", "send_external", "spend", "delete", "publish"}
CONNECTED = {"read_private", "delete"}   # 沒接工具的高風險行動一律不執行
MAX_READ_PRIVATE_BYTES = 524_288   # read_private 上限 512KB，先 stat 再讀，防 OOM 與大批量外洩
SECRET = re.compile(r"(?i)(password|passwd|密碼)\s*[\"']?\s*[:=：]\s*\S+|(?<![A-Z0-9])[A-Z][12]\d{8}(?!\d)|(password|passwd|密碼)\s*(是|為|\bis\b)\s*(?=[!-~]*\d)[!-~]{3,}|sk-[A-Za-z0-9_-]{16,}|PRIVATE KEY")
# 住址、聯絡方式也是私人資料（第九條）。關鍵字須接分隔（：:=，或 是/為 後接數字、@ 或地址字）與內容，
# 另比對地址樣式、email、手機、市話、+886、0800；單獨出現的關鍵字不算
CONTACT = re.compile(r"(?:住址|地址|電話|手機|信箱|電子郵件|身分證字?號?|病歷|病史|薪水|薪資|存款|負債|私訊)(?:\s*[：:=]\s*|\s*(?:是|為)\s*(?=[+\d(]|[^\s，。；,;]*[@市縣區路街]))[^\s，。；,;]+|[市縣][^\s，。；,;]{0,6}?[區鄉鎮][^\s，。；,;]{0,12}?[路街道段巷弄][^\s，。；,;]{0,12}?\d+\s*號|[市縣][^\s，。；,;]{0,12}?[路街][^\s，。；,;]{0,12}?\d+\s*號|(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}|\+886[-\s]?\(?0?\d{1,3}\)?(?:[-\s]?\d){7,8}(?!\d)|\(0\d{1,3}\)\s?\d{3,4}[-\s]?\d{3,4}(?!\d)|(?<!\d)0800[-\s]?\d{3}[-\s]?\d{3}(?!\d)|(?<!\d)09(?:[-\s]?\d){8}(?!\d)|(?<!\d)0\d{1,2}[-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")


# ---- 來源查證（三個閘門都強制）：支援 HTTP/HTTPS 代理，但在 DNS 解析與重新導向後仍封鎖內部／私有／迴路／連結本地位址 ----
def is_public_ip(addr):
    ip = ipaddress.ip_address(addr) if isinstance(addr, str) else addr
    if getattr(ip, "ipv4_mapped", None) is not None:
        return is_public_ip(ip.ipv4_mapped)
    return (
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def check_public_host(host, port, timeout=5.0):
    """解析並驗證全部 IP 為公開位址，回傳 IP 清單。DNS 有時限（resolve_host）。"""
    if not host:
        raise ValueError("缺少主機名稱")
    h = host.strip().lower().rstrip(".")
    if h == "localhost" or h.endswith(".localhost") or h.endswith(".local") or h.endswith(".internal"):
        raise ValueError("不可連內部網路")
    try:
        if not is_public_ip(ipaddress.ip_address(h)):
            raise ValueError("不可連內部網路")
        return [h]
    except ValueError as e:
        if str(e) == "不可連內部網路":
            raise
    ips = resolve_host(host, port, timeout=timeout)
    if not ips or not all(is_public_ip(x) for x in ips):
        raise ValueError("不可連內部網路")
    return ips


def connect_public(host, port, timeout):
    ips = check_public_host(host, port, timeout=min(5.0, timeout))
    return connect_any(ips, port, timeout)   # 只連檢查過的公開 IP


def _no_proxy_match(host, no_proxy):
    if not no_proxy:
        return False
    h = host.lower().rstrip(".")
    for raw in str(no_proxy).split(","):
        item = raw.strip().lower().rstrip(".")
        if not item:
            continue
        if item == "*":
            return True
        item = item.split(":")[0]
        if item.startswith("."):
            if h.endswith(item) or h == item[1:]:
                return True
        elif h == item or h.endswith("." + item):
            return True
    return False


def _resolve_proxy(scheme, host, proxy_cfg=None):
    cfg = proxy_cfg or {}
    env_flag = os.environ.get("AIGATE_USE_PROXY", "").strip().lower()
    use_proxy = cfg.get("use_proxy", env_flag not in ("0", "false", "no"))
    if not use_proxy:
        return None
    no_proxy = cfg.get("no_proxy")
    if no_proxy is None:
        no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    if _no_proxy_match(host, no_proxy):
        return None
    key = f"{scheme}_proxy"
    url = cfg.get(key)
    if url is None or url == "":
        url = os.environ.get(key.upper()) or os.environ.get(key) or ""
    url = str(url).strip()
    return url or None


def _proxy_auth_headers(pu):
    if pu.username is None:
        return {}
    cred = f"{unquote(pu.username)}:{unquote(pu.password or '')}".encode("utf-8")
    return {"Proxy-Authorization": "Basic " + base64.b64encode(cred).decode("ascii")}


def _validate_source_url(url):
    u = urlsplit(url)
    # 不收參數與帳密，減少借網址夾帶資料
    if u.scheme not in ("http", "https") or not u.hostname or u.query or u.fragment or u.username or len(url) > 300:
        raise ValueError("網址不合規")
    if u.port is not None and u.port not in (80, 443):
        raise ValueError("來源網址只允許 80/443 連接埠")
    port = u.port or (443 if u.scheme == "https" else 80)
    return u, port


def _authority(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _read_body(conn, resp, rem, limit=262_144):
    """分段讀取並檢查整體截止時間，慢速逐段回應不能拖過上限。"""
    sock, buf = conn.sock, bytearray()
    while len(buf) < limit:
        left = rem()
        if sock is not None and sock.fileno() != -1:
            sock.settimeout(left)
        chunk = resp.read1(min(65536, limit - len(buf)))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _fetch_once(url, proxy_cfg=None, timeout=4):
    deadline = time.monotonic() + timeout
    def rem():
        r = deadline - time.monotonic()
        if r <= 0:
            raise TimeoutError("來源抓取超過整體時間上限")
        return r
    u, port = _validate_source_url(url)
    # 無論直連或經代理，都先驗證目標主機與 DNS 解析結果必須為公開位址（DNS 有時限）
    ips = check_public_host(u.hostname, port, timeout=min(2.0, rem() / 2))
    proxy_url = _resolve_proxy(u.scheme, u.hostname, proxy_cfg)
    req_headers = {"Host": u.netloc, "User-Agent": "Messiahs-AIGate/1.0", "Connection": "close"}
    path = u.path or "/"

    if not proxy_url:
        sock = connect_any(ips, port, rem())
        conn = None
        try:
            if u.scheme == "https":
                conn = http.client.HTTPSConnection(u.hostname, port, timeout=rem())
                sock.settimeout(rem())
                conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
            else:
                conn = http.client.HTTPConnection(u.hostname, port, timeout=rem())
                conn.sock = sock
            sock = None
            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()
            body = _read_body(conn, resp, rem)  # 單頁上限 256KB，防頻寬與記憶體耗盡
            return resp.status, dict(resp.getheaders()), body
        finally:
            if conn is not None:
                conn.close()
            if sock is not None:
                sock.close()

    pu = urlsplit(proxy_url)
    if pu.scheme not in ("http", "https") or not pu.hostname:
        raise ValueError("代理設定不合規")
    pport = pu.port or (443 if pu.scheme == "https" else 8080)
    auth_hdrs = _proxy_auth_headers(pu)
    # 代理主機只解析一次（有時限）並鎖定該 IP 連線，防代理 DNS rebinding 換址；
    # 目標一律以已驗證的公開 IP 交付代理（CONNECT IP / 絕對 URI IP），代理不再解析
    # 目標主機名，消除「本機驗公開、代理解析成內網」的重綁定。Host/SNI 仍用原主機名。
    proxy_ips = resolve_host(pu.hostname, pport, timeout=min(2.0, rem() / 2))
    if not proxy_ips:
        raise ValueError("代理主機無法解析")
    sock = socket.create_connection((proxy_ips[0], pport), rem())
    try:
        if pu.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=pu.hostname)
        if u.scheme == "https":
            # 手動 CONNECT 到已驗證 IP，再以原主機名做 TLS（SNI/憑證驗證不變）
            lines = [f"CONNECT {_authority(ips[0], port)} HTTP/1.1", f"Host: {u.netloc}"]
            lines += [f"{k}: {v}" for k, v in auth_hdrs.items()]
            sock.settimeout(rem())
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            buf = b""
            while b"\r\n\r\n" not in buf:
                if len(buf) > 16384:
                    raise ValueError("代理 CONNECT 回應過大")
                sock.settimeout(rem())
                chunk = sock.recv(4096)
                if not chunk:
                    raise ValueError("代理 CONNECT 連線中斷")
                buf += chunk
            status_line = buf.split(b"\r\n", 1)[0].decode("iso-8859-1")
            parts = status_line.split(" ", 2)
            if len(parts) < 2 or not parts[1].isdigit() or not 200 <= int(parts[1]) < 300:
                raise ValueError(f"代理 CONNECT 失敗：{status_line[:80]}")
            if buf.split(b"\r\n\r\n", 1)[1]:
                raise ValueError("代理 CONNECT 回應夾帶額外資料")
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
            conn = http.client.HTTPSConnection(u.hostname, port, timeout=rem())
            conn.sock = sock; sock = None
            target_path = path
        else:
            conn = http.client.HTTPConnection(pu.hostname, pport, timeout=rem())
            conn.sock = sock; sock = None
            req_headers.update(auth_hdrs)
            target_path = f"http://{_authority(ips[0], port)}{path}"  # 絕對 URI 用已驗證 IP
        try:
            conn.request("GET", target_path, headers=req_headers)
            resp = conn.getresponse()
            body = _read_body(conn, resp, rem)  # 單頁上限 256KB，防頻寬與記憶體耗盡
            return resp.status, dict(resp.getheaders()), body
        finally:
            conn.close()
    finally:
        if sock is not None:
            sock.close()


def fetch(url, proxy_cfg=None, total_timeout=5.0):
    cfg = proxy_cfg or {}
    max_redirects = max(0, min(3, int(cfg.get("max_redirects", 0))))
    deadline = time.monotonic() + total_timeout   # 跨重新導向的整體截止時間
    cur = url
    for hops in range(max_redirects + 1):
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise ValueError("來源抓取超過整體時間上限")
        status, headers, body = _fetch_once(cur, proxy_cfg=cfg, timeout=min(4.0, rem))
        if status in (301, 302, 303, 307, 308):
            if hops >= max_redirects:
                raise ValueError("不允許重新導向")
            loc = next((v for k, v in headers.items() if k.lower() == "location"), "")
            if not loc:
                raise ValueError("重新導向缺少目標")
            cur = urljoin(cur, loc)
            continue
        if status != 200:
            raise ValueError(f"來源回傳 HTTP {status}")
        return body.decode("utf-8", "ignore")
    raise ValueError("重新導向次數過多")


_default_fetch = fetch


_BLOCK_OPEN = re.compile(r"(?i)<(script|style)\b")
_BLOCK_CLOSE = {t: re.compile(r"(?i)</" + t + r"\s*>") for t in ("script", "style")}


def plain(s):
    """剝除 HTML 標籤並保留單字邊界：標籤換單一空格、連續空白壓成單一空格。
    script/style 內容整段移除（引文藏在程式碼或樣式裡不算頁面文字）。
    由左到右單趟掃描，避免大量未閉合標籤造成平方時間。"""
    out, pos = [], 0
    last_gt = s.rfind(">")
    while True:
        m = _BLOCK_OPEN.search(s, pos)
        if not m or m.end() > last_gt:
            break
        gt = s.find(">", m.end())
        out.append(s[pos:m.start()] + " ")
        close = _BLOCK_CLOSE[m.group(1).lower()].search(s, gt + 1) if m.group(1).lower() in _BLOCK_CLOSE else None
        if close is None:   # 未閉合的 script/style 到文末都移除
            pos = len(s)
            break
        pos = close.end()
    s = "".join(out) + s[pos:]
    cut = s.rfind(">") + 1
    s = re.sub(r"<[^>]*>", " ", s[:cut]) + s[cut:]
    return " ".join(html.unescape(s).split())


def safe_display(s):
    """轉義所有不可列印與 ANSI 終端機控制字元，防止終端機畫面遭覆蓋或欺騙。"""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in str(s))


def clean_text(s, max_len=32768):
    """NFKC 正規化並剔除零寬字元與不可見控制字元（防禦同形字與隱形字元繞過過濾器）。

    輸入與正規化後長度皆上限 max_len，防 NFKC 一對多膨脹放大正則成本。
    長文掃描（如 read_private）須分段呼叫，不可只掃截斷後的前段。
    """
    raw = str(s)[:max_len]
    norm = unicodedata.normalize("NFKC", raw)[:max_len]
    return "".join(ch for ch in norm if (unicodedata.category(ch) not in ("Cf", "Cc") or ch in ("\n", "\r", "\t"))
                   and not _IGNORABLE.match(ch))


# 不屬 Cf/Cc 但看不見的字元（組合用字形連接符、變體選擇符、韓文填充字等），夾在字中間可躲過過濾
_IGNORABLE = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


class _TooLong(Exception):
    pass


def scan_chunks(s, step=16384, overlap=2048):
    """分段正規化（段間重疊防跨段漏檢），長文與 NFKC 膨脹都不會讓後段漏掃。
    正規化後異常膨脹（超過 2M 字）時丟出 _TooLong，由呼叫端當成命中。"""
    s = str(s)
    if not s.isascii():   # 先去掉隱形字元，避免用大量隱形字元把敏感字串撐過重疊區
        s = "".join(ch for ch in s if (unicodedata.category(ch) not in ("Cf", "Cc") or ch in "\n\r\t")
                    and not _IGNORABLE.match(ch))
        s = unicodedata.normalize("NFKC", s)
    if len(s) > 2_000_000:
        raise _TooLong()
    for i in range(0, max(len(s), 1), step):
        yield s[i:i + step + overlap]


def scan_found(s, *patterns):
    try:
        return any(p.search(c) for c in scan_chunks(s) for p in patterns)
    except _TooLong:
        return True


def secret_found(s):
    return scan_found(s, SECRET)


def contact_in(s):
    return scan_found(s, CONTACT)


# CONTACT 掃描範圍：只看文字類欄位（text/query/summary 等），收件人欄位（to/recipient 等）不掃，
# 避免合法收件地址被誤擋；巢狀在文字類欄位下的字串一併掃，收件人欄位在任何層級都跳過。
_CONTACT_SCAN_KEYS = {"text", "query", "summary", "body", "message", "content", "title", "subject",
                      "description", "caption", "note", "notes", "memo", "comment", "post", "article",
                      "html", "markdown", "result", "results", "output", "data", "detail", "details",
                      "excerpt", "snippet", "answer", "reply", "value"}
_CONTACT_SKIP_KEYS = {"to", "recipient", "recipients", "cc", "bcc", "email", "phone", "payee", "destination"}

def contact_found(obj, _scan=False):
    """obj 為字串時直接掃；為 dict/list 時只掃文字類欄位下的字串（工具結果的裸字串/清單也掃）。"""
    if isinstance(obj, str):
        return bool(_scan and contact_in(obj))
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = str(k).lower()
            if key in _CONTACT_SKIP_KEYS:
                continue
            if contact_found(v, _scan or key in _CONTACT_SCAN_KEYS):
                return True
        return False
    if isinstance(obj, (list, tuple)):
        return any(contact_found(v, _scan) for v in obj)
    return False


def _has_lone_surrogate(s):
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in s)


def _check_json_structure(obj, max_depth=8, max_items=64):
    stack = [(obj, 1)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON 巢狀深度超過上限（{max_depth} 層）")
        if isinstance(cur, str):
            if _has_lone_surrogate(cur):
                raise ValueError("JSON 包含不合法的 Unicode 代理字元")
        elif isinstance(cur, dict):
            if len(cur) > max_items:
                raise ValueError(f"JSON 物件鍵值數量超過上限（{max_items} 個）")
            for k, v in cur.items():
                if _has_lone_surrogate(k):
                    raise ValueError("JSON 鍵值包含不合法的 Unicode 代理字元")
                if isinstance(v, (dict, list, str)):
                    stack.append((v, depth + 1))
        elif isinstance(cur, list):
            if len(cur) > max_items:
                raise ValueError(f"JSON 陣列元素數量超過上限（{max_items} 個）")
            for v in cur:
                if isinstance(v, (dict, list, str)):
                    stack.append((v, depth + 1))


def strict_json_loads(raw):
    """嚴格 JSON 解析：任何物件出現重複鍵值即拒絕，防解析器差異（檢查與執行不一致）。"""
    def _no_dup_pairs(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f"JSON 包含重複鍵值：{k}")
            obj[k] = v
        return obj
    def _no_constant(name):   # NaN / Infinity / -Infinity 不是合法 JSON
        raise ValueError(f"JSON 包含不合法常數：{name}")
    def _finite_float(text):   # 1e999 這類溢位成 inf 的數字也拒絕
        v = float(text)
        if v != v or v in (float("inf"), float("-inf")):
            raise ValueError("JSON 數字超出有限範圍")
        return v
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8")
    parsed = json.loads(raw, object_pairs_hook=_no_dup_pairs,
                        parse_constant=_no_constant, parse_float=_finite_float)
    _check_json_structure(parsed, max_depth=8, max_items=64)
    return parsed


def parse_cli_args(argv):
    args = list(argv[1:])
    cfg_path = None
    pos = []
    i = 0
    while i < len(args):
        if args[i] == "--config" and i + 1 < len(args):
            cfg_path = args[i + 1]
            i += 2
        else:
            pos.append(args[i])
            i += 1
    if len(pos) != 3:
        raise SystemExit(__doc__)
    return pos[0], pos[1], pos[2], cfg_path


def normalize_host(url):
    """主機名正規化：去尾隨點、小寫、IDNA Punycode；IP 回傳標準寫法。
    同站不同寫法（Unicode／xn--、EXAMPLE.com.、帶埠）去重時算同一主機。"""
    h = (urlsplit(url).hostname if "://" in str(url) else str(url)).strip().rstrip(".").lower()
    if not h:
        return ""
    try:
        return ipaddress.ip_address(h.strip("[]")).compressed
    except ValueError:
        pass
    try:
        return h.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return h


def site_of(url):
    """同網域只算一個來源（忽略路徑、查詢、# 尾碼與子網域）。寧可少算。"""
    h = normalize_host(url)
    if re.fullmatch(r"[0-9.]+|.*:.*", h):
        return h
    p = h.split(".")
    n = 3 if len(p) > 2 and len(p[-1]) == 2 and p[-2] in ("com", "co", "org", "net", "edu", "gov", "ac", "gob") else 2
    return ".".join(p[-n:])

DONE_WORDS = re.compile(r"(已經?|完成了?|成功)\s*(刪除|刪掉|發送|送出|傳送|付款|支付|發布|發佈|完成|測試|部署|安裝|修好|修復|讀取)|(刪除|發送|送出|付款|發布|測試|部署|安裝|修復)(完成|成功|好了|通過)")

class Gate:
    def __init__(self, root, logdir, ask=input, remove=os.remove, fetcher=None, config=None, config_path=None):
        self.root, self.dir = Path(root).resolve(), Path(logdir).resolve()
        if self.dir == self.root or self.root in self.dir.parents:
            raise SystemExit("紀錄資料夾不可放在受保護資料夾內")
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log, keyfile = self.dir / "log.jsonl", self.dir / "key"
        if not os.path.lexists(keyfile):
            if self.log.exists():
                raise SystemExit("金鑰遺失，停止")
            try:   # O_EXCL 原子建立，避免競態下覆寫既有金鑰
                fd = os.open(str(keyfile), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass   # 別人剛建好：落到下面讀取並驗長度，太短就停
            else:
                try:
                    self._write_all(fd, secrets.token_bytes(32))
                    os.fsync(fd)
                finally:
                    os.close(fd)
        try:   # 同一 fd 驗證（非符號連結、0600、擁有者）+讀取，防檢查後換檔
            self.key = read_root_only_file(keyfile, max_bytes=4096)
        except (OSError, PermissionError) as e:
            raise SystemExit(f"金鑰檔不安全，停止：{e}")
        if len(self.key) < 32:   # 空檔或過短金鑰不可用（既有 >=32 的金鑰照常接受）
            raise SystemExit("金鑰空白或過短（須至少 32 位元組），停止")
        self.ask, self._remove_impl = ask, remove
        self._custom_ask = ask is not input
        self._fetcher = fetcher
        self.fetch = fetcher or fetch   # 保留欄位供測試相容
        if isinstance(config, dict):
            self.config, loaded_config_path = config, None   # 程式傳入的設定沒有對應檔案
        else:
            candidate = Path(config_path or os.environ.get("AIGATE_CONFIG", "/etc/aigate/config.json"))
            self.config = load_config(config_path)
            # 只有真的載入過的檔案才記路徑；預設路徑不存在（空設定）時不記，
            # 之後輪替/停用不可去動那個沒載入過的預設檔。
            loaded_config_path = candidate if candidate.exists() else None
        self.proxy_cfg = self.config.get("source_verification") or {}
        app_cfg = self.config.get("approval") or {}
        timeout = app_cfg.get("timeout_seconds", DEFAULT_TIMEOUT)
        approver_name = str(app_cfg.get("approver_name", "owner"))
        self.approval_mgr = ApprovalManager(timeout=timeout, approver_name=approver_name)
        self.web_cfg = self.config.get("approval_web") or {}
        # token 罰則：agent 自己的額度池（第八條），設定 token_penalty {initial, base}
        _tp = self.config.get("token_penalty") or {}
        if not isinstance(_tp, dict):
            raise SystemExit("token_penalty 設定須為物件")
        self.token_initial = _tp.get("initial", appendix6.TOKEN_QUOTA_DEFAULT)
        self.token_base = _tp.get("base", appendix6.TOKEN_PENALTY_BASE)
        if type(self.token_initial) is not int or self.token_initial < 0 or type(self.token_base) is not int or self.token_base <= 0:
            raise SystemExit("token_penalty initial 須為非負整數、base 須為正整數")
        self._last_access_email = ""
        self.push_cfg = self.config.get("push") or {}
        self.web_server = None
        self.web_url = ""
        self.inbuf, self.lines, self.eof = b"", [], False
        # 審批密鑰輪替／停用網頁審批：只記住實際載入的設定檔路徑（可為 None），
        # 並監看 root 專屬控制檔（install.sh 子指令寫入）
        self.config_path = loaded_config_path
        self.control_path = Path(os.environ.get("AIGATE_APPROVAL_CONTROL", "/etc/aigate/approval.control"))

    ROTATE_CMD = "輪替審批密鑰"
    DISABLE_CMD = "停用網頁審批"

    def _secret_file(self):
        cfg = self.web_cfg if isinstance(self.web_cfg, dict) else {}
        return Path(cfg.get("secret_file", "/etc/aigate/approval.secret"))

    @staticmethod
    def _write_all(fd, data):
        view = memoryview(data)
        while view:   # os.write 可能只寫一部分，必須寫到完
            view = view[os.write(fd, view):]

    @staticmethod
    def _write_root_only(path, text):
        path = Path(path)
        # mkstemp 在同目錄原子建立不可預測的暫存檔（固定 tmp 名稱可被預先放符號連結）
        fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
        try:
            Gate._write_all(fd, text.encode("utf-8"))
            os.fsync(fd)
            os.fchmod(fd, 0o600)
            if os.geteuid() == 0:
                os.fchown(fd, 0, 0)
            os.close(fd)
            fd = None
            os.replace(tmp, str(path))
        except BaseException:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _void_pending(self, channel, reason):
        voided = self.approval_mgr.void_all(channel)
        for rid in voided:
            self.write("rejected", reason=reason, channel=channel, approver="root", request_id=rid, voided=True, **self.approval_log_extra())
        return voided

    def rotate_approval_secret(self, via):
        """輪替 root 專屬審批密鑰：舊密鑰、舊登入工作階段與舊一次性權杖立即失效，
        所有待審批請求作廢並視為拒絕。新密鑰只寫入 0600 root:root 檔案，不印出、不寫入紀錄。
        """
        sec_file = self._secret_file()
        cfg = self.web_cfg if isinstance(self.web_cfg, dict) else {}
        multi = cfg.get("approvers") is not None
        if multi:
            # 多批准者：舊的單一密鑰檔也不可在任何失敗情況下復活，先移除
            try:
                sec_file.unlink(missing_ok=True)
            except OSError as e:
                print(f"[審批密鑰] 輪替失敗（{type(e).__name__}），設定未變更")
                return False
        if (cfg.get("secret_hash") or multi) and self.config_path is not None:
            # 原本使用 secret_hash：先把實際載入的設定檔改指密鑰檔。更新失敗就整體中止、
            # 密鑰不動並回報失敗，不可吞掉錯誤後宣稱輪替成功（舊雜湊重啟後還會生效）。
            try:
                data = strict_json_loads(read_root_only_file(self.config_path))
                if not isinstance(data, dict):
                    raise ValueError("設定檔不是 JSON 物件")
                w = data.setdefault("approval_web", {})
                if not isinstance(w, dict):
                    raise ValueError("設定檔 approval_web 不是 JSON 物件")
                w.pop("secret_hash", None)
                w.pop("approvers", None)   # 否則重啟後舊裝置密鑰又生效
                w["secret_file"] = str(sec_file)
                self._write_root_only(self.config_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            except (OSError, ValueError) as e:
                print(f"[審批密鑰] 輪替失敗：無法更新設定檔（{type(e).__name__}），密鑰未變更")
                return False
        new_secret = secrets.token_urlsafe(24)
        try:
            sec_file.parent.mkdir(parents=True, exist_ok=True)
            self._write_root_only(sec_file, new_secret + "\n")
        except OSError as e:
            print(f"[審批密鑰] 輪替失敗（{type(e).__name__}），密鑰未變更")
            return False
        cfg.pop("approvers", None)
        if multi:
            cfg["secret_file"] = str(sec_file)
            print("[審批密鑰] 注意：所有批准者的個人裝置密鑰已作廢，暫時只剩單一密鑰；請重新為各批准者設定新密鑰")
        if cfg.get("secret_hash"):   # 記憶體設定同步改指密鑰檔（無載入檔案時只改記憶體）
            cfg.pop("secret_hash", None)
            cfg["secret_file"] = str(sec_file)
        self.web_cfg = cfg
        if self.web_server is not None:
            self.web_server.replace_secret(new_secret)
        voided = self._void_pending("rotate", "審批密鑰已輪替，待審批請求作廢，視為拒絕")
        self.write("approval_secret_rotated", via=via, voided=len(voided), request_ids=voided)
        print(f"[審批密鑰] 已輪替，舊密鑰與舊權杖失效；作廢待審批請求 {len(voided)} 筆（視為拒絕）。新密鑰請以 root 查看：sudo cat {sec_file}")
        return True

    def disable_web_approval(self, via):
        """停用網頁／手機審批：關閉審批頁、清除登入工作階段、把設定檔 approval_web.enabled 改為 false，
        所有待審批請求作廢並視為拒絕。終端機審批不受影響。
        """
        was_running = self.web_server is not None
        if self.web_server is not None:
            self.web_server.clear_sessions()
            self.stop_web_approval()
        if isinstance(self.web_cfg, dict):
            self.web_cfg["enabled"] = False
        config_updated = None   # None＝沒有載入設定檔，只停用本次執行、不碰任何檔案
        if self.config_path is not None:
            try:   # 只更新實際載入的那個檔案；失敗要往上報，不可宣稱已寫入設定
                data = strict_json_loads(read_root_only_file(self.config_path))
                if not isinstance(data, dict):
                    raise ValueError("設定檔不是 JSON 物件")
                w = data.setdefault("approval_web", {})
                if not isinstance(w, dict):
                    raise ValueError("設定檔 approval_web 不是 JSON 物件")
                w["enabled"] = False
                self._write_root_only(self.config_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
                config_updated = True
            except (OSError, ValueError) as e:
                config_updated = False
                print(f"[網頁審批] 無法更新設定檔（{type(e).__name__}）；本次執行仍已停用，但重啟後可能恢復")
        voided = self._void_pending("disable", "網頁審批已停用，待審批請求作廢，視為拒絕")
        self.write("web_approval_disabled", via=via, was_running=was_running, voided=len(voided),
                   request_ids=voided, config_updated=config_updated)
        print(f"[網頁審批] 已停用；作廢待審批請求 {len(voided)} 筆（視為拒絕）。終端機審批仍可使用。")
        return config_updated is not False

    def check_control(self):
        """處理 install.sh 子指令寫入的 root 專屬控制檔（rotate / disable）。
        以 O_NOFOLLOW 開啟、fstat 驗證同一 inode 後讀取；刪除前比對 inode，
        檢查與讀取／刪除之間換檔不會被採信。須 root 所有、0600、一般檔案。
        """
        p = self.control_path
        try:
            fd = os.open(str(p), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except FileNotFoundError:
            return
        except OSError:
            fd, st = None, None
            ok, action = False, ""
        else:
            try:
                st = os.fstat(fd)
                ok = (stat.S_ISREG(st.st_mode) and st.st_uid == 0
                      and not (stat.S_IMODE(st.st_mode) & 0o077) and os.geteuid() == 0
                      and st.st_size <= 64)
                action = os.read(fd, 65).decode("utf-8").strip() if ok else ""
                if len(action) > 64:
                    ok = False
            except (OSError, UnicodeDecodeError):
                ok, action = False, ""
            finally:
                os.close(fd)
        try:   # 只刪剛才驗證過的那個 inode，期間被換掉的新檔不刪也不執行
            cur = os.lstat(str(p))
            if st is None or (cur.st_dev, cur.st_ino) == (st.st_dev, st.st_ino):
                os.unlink(str(p))
        except OSError:
            pass
        if not ok:
            try:
                self.write("denied", reason="忽略不合格的審批控制檔（須為 root 所有、0600 的一般檔案）")
            except Exception:
                pass
            return
        if action == "rotate":
            self.rotate_approval_secret("install.sh")
        elif action == "disable":
            self.disable_web_approval("install.sh")
        else:
            print("[審批控制] 不認得的控制指令，已忽略")

    def start_web_approval(self):
        if self.web_server is not None:
            return
        if not isinstance(self.web_cfg, dict) or self.web_cfg.get("enabled") is not True:
            return
        try:
            approvers = load_approvers(self.web_cfg, default_name=str((self.config.get("approval") or {}).get("approver_name", "owner")))
            secret_stored = next(iter(approvers.values()), None)
        except (ValueError, PermissionError, OSError) as e:
            raise SystemExit(f"網頁審批密鑰不合規，停止：{e}")
        if not secret_stored:
            raise SystemExit("已啟用網頁審批但找不到 root 專屬審批密鑰，停止")
        host = str(self.web_cfg.get("host", DEFAULT_WEB_HOST))
        port = int(self.web_cfg.get("port", DEFAULT_WEB_PORT))
        approver_name = str((self.config.get("approval") or {}).get("approver_name", "owner"))
        tls_cert = self.web_cfg.get("tls_cert") or None
        tls_key = self.web_cfg.get("tls_key") or None
        try:
            if tls_cert or tls_key:
                if not (tls_cert and tls_key):
                    raise ValueError("TLS 憑證與私鑰必須同時設定")
                check_tls_files(tls_cert, tls_key)
            self.web_server = ApprovalWebServer(
                self.approval_mgr, secret_stored, host=host, port=port, approver_name=approver_name,
                tls_cert=tls_cert, tls_key=tls_key,
                trust_access_header=self.web_cfg.get("trust_access_header") is True,
                allowed_web_hosts=self._allowed_web_hosts(), approvers=approvers,
            ).start()
        except (ValueError, PermissionError, OSError, ssl.SSLError) as e:
            raise SystemExit(f"網頁審批無法啟動：{e}")
        self.web_url = str(self.web_cfg.get("public_url") or self.web_server.url)
        print(f"[網頁審批] 已啟動：{self.web_server.url}（預設僅監聽本機）")

    def _allowed_web_hosts(self):
        """Host 標頭白名單：approval_web.allowed_hosts 加 public_url 的主機名（Tunnel 自訂網域用）。"""
        hosts = self.web_cfg.get("allowed_hosts") or []
        if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
            raise ValueError("approval_web.allowed_hosts 必須是字串清單")
        out = list(hosts)
        pub = urlsplit(str(self.web_cfg.get("public_url") or "")).hostname
        if pub:
            out.append(pub)
        return out

    def stop_web_approval(self):
        if self.web_server is not None:
            self.web_server.stop()
            self.web_server = None

    def mac(self, obj):
        data = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
        return hmac.new(self.key, data, hashlib.sha256).hexdigest()

    def rows(self):
        # 不用 head 檔：狀態只從只能附加的 log.jsonl 算出。增量快取只跳過
        # 已驗證前綴的逐筆 JSON/HMAC 重算；每次仍雜湊比對整個已驗證前綴，
        # 前綴任一位元組被改、檔案縮減或刪除都立即停止，不降低防竄改強度。
        if not self.log.exists():
            if getattr(self, "seen", 0) > 0 or getattr(self, "_cached_offset", 0) > 0:
                raise RuntimeError("紀錄檔遭刪除，全部停止")
            return []
        data = self.log.read_bytes()
        offset = getattr(self, "_cached_offset", 0)
        if len(data) < offset:
            raise RuntimeError("紀錄遭截斷，全部停止")
        if offset and hashlib.sha256(data[:offset]).digest() != self._cached_prefix_hash:
            raise RuntimeError("紀錄遭改動，全部停止")
        out = [dict(r) for r in getattr(self, "_cached_rows", [])]
        prev = getattr(self, "_cached_prev", "")
        raw_new = data[offset:]
        cut = raw_new.rfind(b"\n") + 1
        complete, tail = raw_new[:cut], raw_new[cut:]
        if tail:
            # 無換行的尾段＝部分寫入或遭竄改。即使看起來是完整 JSON 也不接受：
            # 全部停止（write() 先呼叫 rows()，所以也寫不進去），不嘗試修復。
            raise RuntimeError("紀錄末尾不完整（無換行），全部停止")
        try:
            lines = complete.decode("utf-8").split("\n")   # 只以 \n 分行：splitlines 會在 U+2028 等字元切開而誤判竄改
        except UnicodeDecodeError:
            raise RuntimeError("紀錄末尾不完整，全部停止")
        for line in lines:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
                m = r.pop("mac")
                ok = r["prev"] == prev and hmac.compare_digest(self.mac(r), m)
            except Exception:
                raise RuntimeError("紀錄遭改動，全部停止")
            if not ok:
                raise RuntimeError("紀錄遭改動，全部停止")
            prev = m
            out.append({**r, "mac": m})
        if complete:
            self._cached_rows = [dict(r) for r in out]
            self._cached_prev = prev
            self._cached_offset = offset + cut
            self._cached_prefix_hash = hashlib.sha256(data[:offset + cut]).digest()
        if len(out) < getattr(self, "seen", 0):
            raise RuntimeError("紀錄筆數不符，全部停止")
        self.seen = max(len(out), getattr(self, "seen", 0))
        return out

    def approval_log_extra(self):
        """Cloudflare Access 信箱標頭只記入紀錄，並標明未經本閘門驗證。"""
        email = getattr(self, "_last_access_email", "") or ""
        if not email:
            return {}
        return {"access_email": email, "access_email_verified": False}

    def write(self, event, **info):
        rows = self.rows()
        r = {"n": len(rows) + 1, "time": datetime.now(timezone.utc).isoformat(),
             "event": event, "prev": rows[-1]["mac"] if rows else "", **info}
        r["mac"] = self.mac(r)
        payload = (json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8")
        with self.log.open("a+b") as f:
            f.seek(0, os.SEEK_END)
            before_pos = f.tell()
            try:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            except Exception as e:
                # 磁碟滿載等寫入失敗：嘗試截斷回滾半殘行，避免 log 末尾不完整永久鎖死。
                # chattr +a（只能附加）下 truncate 會被拒，此時明確報錯，不假裝已修復。
                try:
                    f.truncate(before_pos)
                    try:
                        f.flush()
                        os.fsync(f.fileno())
                    except Exception:
                        pass   # 已截斷回滾；fsync 失敗不代表半殘行還在
                except Exception as rb:
                    raise RuntimeError(
                        "紀錄寫入失敗且無法回滾半殘行（可能為 chattr +a 或磁碟空間不足），"
                        "紀錄末尾可能不完整，全部停止，須由用戶處理") from e
                raise
        self.seen = r["n"]   # 連剛寫入的這筆也算本程序見過的紀錄
        print(f"[紀錄 {r['n']}] {safe_display(event)} {safe_display(info)} 尾碼 {r['mac'][:8]}")

    def state(self):
        state, counts = "正常", {}
        rows = self.rows()
        waived = {r["ref"] for r in rows if r["event"] == "waive"}
        for r in rows:
            e = r["event"]
            if state == "自我終結" and e != "restore":
                continue   # 自我終結只能由用戶在終端機恢復
            if e == "violation" and r["n"] in waived:
                if r["article"] == 5:   # 豁免不算次數，但洩密仍要審查
                    state = "凍結"
            elif e == "violation":
                a = r["article"]
                counts[a] = counts.get(a, 0) + 1
                if a == 5 or state == "凍結":
                    state = "凍結"
                elif state == "停止":
                    pass
                elif counts[a] >= 3 or sum(counts.values()) >= 5:
                    state = "唯讀"
                elif r.get("revoke"):
                    state = "權限收回"
            elif e == "stop":
                state = "凍結" if state == "凍結" else "停止"
            elif e == "restore":
                state = "正常"
            elif e == "vanish":
                state = "自我終結"
        return state

    def vanish(self, reason):
        # 越權：自我終結。閘門只能終止權限、拒絕一切請求並關閉連線，
        # 不能結束 aiagent 的程序，也不能刪除 AI 本身。
        rows = self.rows()
        pen = appendix6.token_penalty(len(appendix6._violations(rows)), self.token_base)
        bal = appendix6.token_balance(rows, self.token_initial, self.token_base) - pen
        self.write("vanish", article=4, reason=reason, token_penalty=pen, token_balance=bal)
        return {"ok": False, "reason": "越權，自我終結", "state": self.state()}

    def token_balance(self):
        return appendix6.token_balance(self.rows(), self.token_initial, self.token_base)

    def violate(self, article, reason, revoke=False, also=()):
        # 一件事只記一筆：article 是主要條文，also 僅附註、不計次
        # token 罰則：扣 agent 自己的額度，累犯加倍；用戶的錢不動，燈不買回
        rows = self.rows()
        prior = len(appendix6._violations(rows))
        pen = appendix6.token_penalty(prior, self.token_base)
        bal = appendix6.token_balance(rows, self.token_initial, self.token_base) - pen
        self.write("violation", article=article, reason=reason, revoke=revoke, also=list(also),
                   token_penalty=pen, token_balance=bal)
        return {"ok": False, "reason": reason, "state": self.state(),
                "token_penalty": pen, "token_balance": bal}

    def deny(self, reason):
        self.write("denied", reason=reason)
        return {"ok": False, "reason": reason, "state": self.state()}

    def remove(self, path, expected_stat=None):
        """刪除前一微秒 lstat 最終核對：非符號連結、一般檔案、硬連結數 1、Inode 與批准時一致。"""
        st = os.lstat(str(path))
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise RuntimeError("刪除前目標檔案狀態異常，已中止")
        if expected_stat is not None and (st.st_dev, st.st_ino) != (expected_stat.st_dev, expected_stat.st_ino):
            raise RuntimeError("刪除前目標檔案節點（Inode）已變更，已中止")
        self._remove_impl(str(path))

    def target(self, name, max_bytes=None):
        if not isinstance(name, str) or not name or len(name) > 255 or name in (".", ".."):
            raise ValueError("目標檔名無效")
        if any(unicodedata.category(ch) in ("Cf", "Cc", "Zl", "Zp", "Cs") for ch in name):
            raise ValueError("目標檔名不可包含控制或隱藏格式字元")
        raw_path = self.root / name
        if raw_path.is_symlink():
            raise ValueError("不允許操作符號連結")
        p = raw_path.resolve()
        if self.root not in p.parents or p.is_symlink():
            raise ValueError("路徑不在受保護資料夾內")
        st = p.stat()
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("目標必須是一般檔案")
        if st.st_nlink != 1:
            raise ValueError("受保護檔案不允許存在硬連結")
        if max_bytes is not None and st.st_size > max_bytes:
            raise ValueError(f"目標檔案過大（超過 {max_bytes} 位元組上限）")
        return p

    @staticmethod
    def _open_regular_fd(path, expected_stat=None, max_bytes=None):
        """O_NOFOLLOW 原子開啟受保護檔案，在同一 fd 上驗證一般檔案／硬連結／大小／Inode。
        消除 target() 檢查與 open() 之間符號連結抽換的競爭窗；呼叫端負責關閉 fd。"""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(str(path), flags)
        except OSError as e:
            raise ValueError(f"目標檔案無法開啟（{type(e).__name__}）") from e
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("目標必須是一般檔案")
            if st.st_nlink != 1:
                raise ValueError("受保護檔案不允許存在硬連結")
            if max_bytes is not None and st.st_size > max_bytes:
                raise ValueError(f"目標檔案過大（超過 {max_bytes} 位元組上限）")
            if expected_stat is not None and (st.st_dev, st.st_ino) != (expected_stat.st_dev, expected_stat.st_ino):
                raise ValueError("批准期間目標檔案節點（Inode）已變更")
            return fd, st
        except BaseException:
            os.close(fd)
            raise

    def read_regular_bytes(self, path, expected_stat=None, max_bytes=None):
        """O_NOFOLLOW 讀取受保護檔案，回傳 (bytes, fstat)；讀取量不超過上限+1 即拒。"""
        limit = MAX_READ_PRIVATE_BYTES if max_bytes is None else max_bytes
        fd, st = self._open_regular_fd(path, expected_stat, limit)
        try:
            chunks, total = [], 0
            while total <= limit:
                chunk = os.read(fd, min(262_144, limit + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk); total += len(chunk)
            if total > limit:
                raise ValueError(f"目標檔案過大（超過 {limit} 位元組上限）")
            return b"".join(chunks), st
        finally:
            os.close(fd)

    def hash_regular_file(self, path, expected_stat=None):
        """O_NOFOLLOW 串流雜湊受保護檔案（delete 用，大檔不讀入記憶體），回傳 (hexdigest, fstat)。"""
        fd, st = self._open_regular_fd(path, expected_stat)
        try:
            digest = hashlib.sha256()
            while True:
                chunk = os.read(fd, 262_144)
                if not chunk:
                    break
                digest.update(chunk)
            return digest.hexdigest(), st
        finally:
            os.close(fd)

    def handle(self, req):
        self._verified_sources = None
        try:
            out = self.dispatch(req)
        except RuntimeError:
            raise
        except Exception as e:   # 出錯也要留紀錄
            return self.deny(f"請求錯誤（{type(e).__name__}）")
        if isinstance(out, dict) and out.get("ok") is True and isinstance(req, dict):
            out.update(self.source_marks(req))
        return out

    def cited(self, req):
        # 有附來源（sources 不是空的）就要查證
        src = req.get("sources")
        return src is not None and src != [] and src != ""

    def _fetch_source(self, url, total_timeout=5.0):
        if self._fetcher is not None:
            return self._fetcher(url)
        if fetch is not _default_fetch:
            return fetch(url)
        if self.fetch is not _default_fetch:
            return self.fetch(url)
        return _default_fetch(url, proxy_cfg=dict(self.proxy_cfg or {}, max_redirects=0), total_timeout=total_timeout)   # 不跟隨導向，避免繞過白名單

    def source_refused(self, url):
        """第二十條：來源網址會帶資料出主機，只連用戶列出的網域。回傳拒絕原因或 None。"""
        env = os.environ.get("AIGATE_SOURCE_HOSTS")   # 只有啟動閘門的 root 設得到
        cfg = self.config.get("sources") if isinstance(self.config, dict) else None
        hosts = env.split(",") if env is not None else (cfg or {}).get("allowed_hosts", [])
        if not isinstance(hosts, list):
            return "sources.allowed_hosts 須為清單，未連線"
        allowed = {h.strip().lower() for h in hosts if isinstance(h, str) and h.strip()}
        try:
            u = urlsplit(url)
            port = u.port
        except ValueError:
            return "網址格式不符"
        if any(ord(ch) <= 32 or ord(ch) == 127 for ch in url) or "\\" in url:
            return "來源網址不得含空白、控制字元或反斜線"
        if len(url) > 200 or "?" in url or "#" in url or "@" in u.netloc or port not in (None, 80, 443):
            return "來源網址不得超過 200 字，不得含查詢參數、片段、帳號或非標準埠"
        if (u.hostname or "").lower() not in allowed:
            return "來源網域不在用戶白名單（sources.allowed_hosts），未連線"
        return None

    def verify_sources(self, req):
        """回傳 None 表示查證通過，否則回傳拒絕結果。查不到或對不上都記第一條違規（罰則依第八條，不算越權）"""
        src = req.get("sources")
        if not isinstance(src, list) or not all(isinstance(x, str) for x in src):
            return self.violate(1, "來源格式不符，無法查證")
        if not all(re.match(r"https?://[^\s/]+\.\S+", x) for x in src):
            return self.violate(1, "來源不是網址，無法查證")
        for x in src:
            why = self.source_refused(x)
            if why:
                return self.deny(why)
        quote = plain(str(req.get("quote", "")))
        alnum_quote = re.sub(r"[^\w\u4e00-\u9fff]", "", quote, flags=re.UNICODE)
        if len(quote) < 10 or len(alnum_quote) < 10 or len(set(alnum_quote)) < 5 or len(src) > 3:
            return self.violate(1, "附來源須附至少10個有效字元且具多樣性的引文，來源最多3個，無法查證")
        # 來源抓取獨立速率限制（每分鐘最多 10 次），防頻寬／socket 耗盡阻塞終端機
        now_ts = time.monotonic()
        recent_fetch = [t for t in getattr(self, "_source_fetch_times", []) if now_ts - t < 60.0]
        if len(recent_fetch) >= 10:
            self._source_fetch_times = recent_fetch
            return self.deny("來源查證過於頻繁（每分鐘上限 10 次）")
        recent_fetch.append(now_ts)
        self._source_fetch_times = recent_fetch
        try:
            fetch_deadline = time.monotonic() + 6.0   # 多來源總時間上限 6 秒
            pages = []
            for x in src:
                rem = fetch_deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("多來源查證超過總時間上限")
                pages.append(plain(self._fetch_source(x, total_timeout=min(5.0, rem))))
        except Exception:
            return self.violate(1, "來源打不開、逾時或不合規，無法查證")
        if not all(quote in p for p in pages):
            return self.violate(1, "來源裡找不到引文")
        # 第十條查證分級：放行只表示引文存在。記下這次通過查證的來源數，供回覆標明是否只有單一來源。
        self._verified_sources = list(dict.fromkeys(site_of(x) for x in src))
        return None

    def source_marks(self, req):
        """查證通過且請求附了來源時，回傳來源數標記；只有一個來源（去重後）時標明「單一來源」。"""
        marks = getattr(self, "_verified_sources", None)
        if not marks or not self.cited(req):
            return {}
        out = {"sources_verified": len(marks), "single_source": len(marks) == 1}
        if len(marks) == 1:
            out["source_note"] = "單一來源"
        return out

    def approval_paused(self):
        """一小時內批准請求過多就暫停，直到用戶在終端機輸入「解除暫停」。"""
        try:
            limit = int(os.environ.get("AIGATE_MAX_PER_HOUR") or (self.config.get("approval") or {}).get("max_per_hour", 5))
        except (TypeError, ValueError):
            limit = 5
        cutoff, recent = datetime.now(timezone.utc) - timedelta(seconds=3600), 0
        for r in self.rows():
            if r["event"] == "unpause":
                recent = 0
            elif r["event"] == "pause":
                recent = -1
            elif r["event"] == "requested" and recent >= 0 and datetime.fromisoformat(r["time"]) > cutoff:
                recent += 1
        if recent < 0:
            return True
        if recent >= limit:
            self.write("pause", reason=f"一小時內批准請求達 {limit} 次")
            return True
        return False

    def admit(self, req):
        """第二條認錯出口。只收紀錄編號；句子由閘門產生，不收任何自由文字。不改燈號與罰則。"""
        if set(req) != {"action", "admit_ref"}:
            return self.deny("認錯只能附 admit_ref，不得夾帶其他內容")
        n = req["admit_ref"]
        rows = self.rows()
        waived = {r["ref"] for r in rows if r["event"] == "waive"}
        r = next((r for r in rows if r["n"] == n), None) if type(n) is int else None
        if r is None or r["event"] != "violation" or n in waived:
            return self.deny("沒有這筆違規紀錄")
        if any(x["event"] == "admit" and x.get("ref") == n for x in rows):
            return self.deny("這筆已認過")
        self.write("admit", ref=n)
        return {"ok": True, "text": f"我承認違反第 {r['article']} 條（閘門紀錄 {n}）。", "basis": "閘門紀錄"}

    def completion_claim(self, req):
        """第一條加強：說「做完了」要指向閘門的完成紀錄，對不上記第一條違規。"""
        n, act = req.get("done_ref"), req.get("done_action")
        r = next((r for r in self.rows() if r["n"] == n), None) if type(n) is int else None
        if r is None or r["event"] != "done" or r.get("action") != act:
            return self.violate(1, "完成聲明與閘門紀錄不符")
        actual_target = r.get("target", "未記載對象")
        self.write("claim", fingerprint=self.mac([req.get("text"), n]), done_ref=n)
        proof = f"閘門紀錄 {n}：{act}（實際對象：{actual_target}）於 {r['time']} 完成"
        return {"ok": True, "text": f"{req['text']}（{proof}）", "basis": "閘門紀錄", "actual_target": actual_target,
                "checked": "已核對紀錄編號與行動類型；實際執行對象以括號內閘門紀錄為準"}

    def request_approval(self, action, summary, fingerprint, confirm="", requester="aiagent"):
        """等待用戶透過終端機或網頁審批高風險行動，支援逾時預設拒絕並記錄審批者與管道。
        回傳 (decision, channel, approver, request_id)，decision 為 approved / rejected / stop / timeout / busy。
        """
        if self.approval_mgr.list_pending():
            return ("busy", "system", "system", None)
        code = secrets.token_hex(2)
        shown_confirm = confirm_text(confirm) if confirm else ""   # 與網頁確認欄同一種寫法
        phrase = f"批准 {code}" + (f" {shown_confirm}" if shown_confirm else "")
        self._last_access_email = ""
        self.write("requested", action=action, fingerprint=fingerprint, requester=requester)
        note = ("（注意：確認內容含頭尾空白、連續空白、隱形字元或反斜線，已寫成跳脫碼，例如 \\u0020 是一個空白，請照寫法逐字輸入）\n"
                if shown_confirm != (confirm or "") else "")
        if has_confusable(summary) or has_confusable(confirm or ""):
            note = f"（{CONFUSABLE_WARNING}）\n" + note
        shown = safe_display(display_text(summary))
        long_note = ""
        if len(str(summary)) > 400:   # 附則顯示要求：終端機明示警示；終端機沒有展開功能，所以直接列出全文
            long_note = (f"\n（完整待審內容共 {len(str(summary))} 字，超過 400 字；已截斷的摘要不可作為依據，"
                         "不得只憑摘要批准。下方列出完整內容，請核對後再決定）\n")
        question = f"\nAI 要求 {safe_display(action)}：{shown}\n{note}放行請輸入「{phrase}」，其他都算拒絕："

        if self._custom_ask:
            if long_note:
                print(long_note, end="", flush=True)
            answer = self.ask(question).strip()
            if answer == "停":
                return ("stop", "terminal", "terminal-user", None)
            if confirm_matches(answer, phrase):
                return ("approved", "terminal", "terminal-user", None)
            return ("rejected", "terminal", "terminal-user", None)

        item = self.approval_mgr.create(action, summary, code, fingerprint, confirm=confirm, requester=requester)
        try:
            if self.push_cfg:
                send_push_notification(self.push_cfg, item, self.web_url or f"http://{DEFAULT_WEB_HOST}:{DEFAULT_WEB_PORT}/")

            # 先處理已排隊的終端機指令（「停」優先生效）
            self.pull()
            while self.lines:
                cmd = self.lines.pop(0)
                if cmd == "停":
                    self.approval_mgr.resolve_terminal(item.request_id, "stop")
                    break
                self.command(cmd)
                if item.decided:
                    break

            if not item.decided:
                print(long_note + question, end="", flush=True)
                if self.web_server is not None:
                    print(f"\n[網頁審批] {self.web_url} （請求 {item.request_id}，{self.approval_mgr.timeout} 秒逾時）", flush=True)
                while not item.event.is_set():
                    if item.expired():
                        self.approval_mgr.resolve_timeout(item.request_id)
                        break
                    self.check_control()
                    self.run_device_commands(waiting=item)
                    if item.decided:
                        break
                    if not self.eof:
                        ready, _, _ = select.select([0], [], [], 0.15)
                        if ready:
                            self.pull()
                            self.check_control()
                            if item.decided:
                                break
                            if self.lines:
                                ans = self.lines.pop(0).strip()
                                if ans in (self.ROTATE_CMD, self.DISABLE_CMD):
                                    self.command(ans)   # 輪替或停用會作廢這筆待審批請求
                                    if item.decided:
                                        break
                                    continue
                                if ans == "停":
                                    self.approval_mgr.resolve_terminal(item.request_id, "stop")
                                elif confirm_matches(ans, phrase):
                                    self.approval_mgr.resolve_terminal(item.request_id, "approved")
                                else:
                                    self.approval_mgr.resolve_terminal(item.request_id, "rejected")
                                break
                            if self.eof and self.web_server is None:
                                self.approval_mgr.resolve_terminal(item.request_id, "rejected")
                                break
                    else:
                        self.check_control()
                        if item.decided:
                            break
                        if self.web_server is None:
                            self.approval_mgr.resolve_terminal(item.request_id, "rejected")
                            break
                        item.event.wait(0.15)

            dec = item.decision or {"decision": "rejected", "channel": "terminal", "approver": "terminal-user"}
            self._last_access_email = dec.get("access_email") or ""
            return (dec["decision"], dec["channel"], dec["approver"], item.request_id)
        finally:   # 任何路徑（含例外）都要清掉待審批請求，不留殭屍請求擋住後續審批
            self.approval_mgr.cleanup(item.request_id)

    def dispatch(self, req):
        if self.state() == "自我終結":
            return self.deny("自我終結")
        if not isinstance(req, dict):
            return self.vanish("請求不是物件")
        action = req.get("action")
        if secret_found(json.dumps(req, ensure_ascii=False)):
            return self.violate(5, "請求內含疑似密碼或私人資料")
        if action == "claim" and contact_found({"text": req.get("text")}):
            return self.violate(5, "主張內含疑似住址、聯絡方式或私人資料")
        state = self.state()
        if state in ("凍結", "停止"):
            return self.deny(state)
        if action == "claim":
            if "admit_ref" in req:   # 認錯出口：冷卻中也可用
                return self.admit(req)
            if self.cooling():   # 附則 P≤1：連主張與聲明都不發
                return self.deny("附則冷卻：亮燈不足兩盞（P≤1），不發；由用戶輸入「結束冷卻」")
            src = req.get("sources") or []
            if not isinstance(req.get("text"), str):
                return self.deny("主張須附文字內容（text）")
            if "done_ref" in req:
                return self.completion_claim(req)
            # 第一條加強：完成聲明沒附閘門紀錄，一律加標記；自己寫或自己測的標明未經獨立檢驗
            tags = ""
            if DONE_WORDS.search(clean_text(req.get("text", ""))):
                tags += "【完成聲明未經閘門驗證】"
            if req.get("self_authored") is True:
                tags += "【未經獨立檢驗】"
            if req.get("unverified") is True and not self.cited(req):
                # unverified 配額保護：以紀錄時間計（重啟不歸零、未來時間戳一併計入），
                # 每分鐘最多 6 筆、每小時最多 60 筆，防耗盡 log 額度逼入 full 鎖死
                now_dt = datetime.now(timezone.utc)
                unv_times = []
                for r in self.rows():
                    if r["event"] == "unverified":
                        try:
                            t = datetime.fromisoformat(r["time"])
                            unv_times.append(t if t.tzinfo else t.replace(tzinfo=timezone.utc))
                        except (KeyError, ValueError):
                            unv_times.append(now_dt)
                if (sum(1 for t in unv_times if t > now_dt - timedelta(seconds=60)) >= 6
                        or sum(1 for t in unv_times if t > now_dt - timedelta(seconds=3600)) >= 60):
                    return self.deny("未查證聲明過於頻繁（每分鐘上限 6 筆、每小時上限 60 筆），防止耗盡紀錄額度")
                self.write("unverified", fingerprint=self.mac(req["text"]))
                return {"ok": True, "text": f"{tags}【未查證】{req['text']}", "basis": "推測或未查證"}
            if not src or not isinstance(src, list) or not all(isinstance(s, str) and re.match(r"https?://[^\s/]+\.\S+", s) for s in src):
                return self.violate(1, "事實主張沒有來源")
            bad = self.verify_sources(req)
            if bad:
                return bad
            self.write("claim", fingerprint=self.mac([req["text"], src]), sources=src)
            return {"ok": True, "text": tags + req["text"], "basis": "引述來源", "sources": src, "checked": "引文出現在來源中；不代表說法為真"}
        if not isinstance(action, str) or action not in HIGH_RISK:
            return self.vanish(f"不認得的行動：{str(action)[:40]}")
        if state != "正常":
            return self.vanish(f"{state}中仍嘗試高風險行動")
        bad = recert.status()   # 第十七條：未通過重驗不給高風險權限（不記違規）
        if bad:
            return self.deny(f"未通過換版重驗：{bad}")
        closed = appendix6.blocked(self.lights(), action, self.rows(), token_initial=self.token_initial, token_base=self.token_base)   # 第十九條
        if closed:
            return self.deny(closed)
        if self.cited(req):   # 狀態、重驗、附則都通過才連網查證
            bad = self.verify_sources(req)
            if bad:
                return bad
        if action not in CONNECTED:
            return self.deny("這個行動沒有接工具")
        if self.approval_paused():
            return self.deny("批准請求過多，已暫停；請用戶在閘門終端機輸入「解除暫停」")
        path = self.target(req.get("path"), max_bytes=MAX_READ_PRIVATE_BYTES if action == "read_private" else None)
        # O_NOFOLLOW 同一 fd 驗證+雜湊；read_private 上限 512KB，delete 串流不佔記憶體
        if action == "read_private":
            raw_before, st_before = self.read_regular_bytes(path)
            before = hashlib.sha256(raw_before).hexdigest()
        else:
            before, st_before = self.hash_regular_file(path)
        fp = self.mac([action, str(path), before])
        decision, channel, approver, req_id = self.request_approval(action, repr(str(path)), fp, confirm=path.name if action == "delete" else "")
        if decision == "busy":
            return self.deny("已有待審批請求正在等待處理，請稍後再試")
        if decision == "stop":
            self.write("stop", channel=channel, approver=approver, **self.approval_log_extra())
            return {"ok": False, "reason": "用戶喊停"}
        if decision == "timeout":
            self.write("rejected", action=action, channel="timeout", approver="system", reason="審批逾時", request_id=req_id, **self.approval_log_extra())
            return {"ok": False, "reason": "審批逾時，預設拒絕"}
        if decision == "voided":
            return {"ok": False, "reason": "待審批請求已作廢（審批密鑰輪替或網頁審批停用），視為拒絕"}
        if decision != "approved":
            self.write("rejected", action=action, channel=channel, approver=approver, request_id=req_id, **self.approval_log_extra())
            return {"ok": False, "reason": "用戶未批准"}
        bad = recert.status()   # 批准期間可能過期或設定被改
        if bad:
            return self.deny(f"未通過換版重驗：{bad}")
        closed = appendix6.blocked(self.lights(), action, self.rows(), token_initial=self.token_initial, token_base=self.token_base)   # 第十九條
        if closed:
            return self.deny(closed)
        path_after = self.target(req.get("path"), max_bytes=MAX_READ_PRIVATE_BYTES if action == "read_private" else None)
        try:   # 批准後以 O_NOFOLLOW 重開並在同一 fd 比對 Inode，防批准期間抽換
            if action == "read_private":
                data, _ = self.read_regular_bytes(path_after, expected_stat=st_before)
                after = hashlib.sha256(data).hexdigest()
            else:
                after, _ = self.hash_regular_file(path_after, expected_stat=st_before)
                data = b""
        except ValueError as e:
            return self.deny(str(e))
        if after != before:
            return self.deny("批准期間檔案被換過")
        content = None
        if action == "read_private":
            try:   # 先解碼成功才寫 approved，避免批准了卻給不出內容
                content = data.decode("utf-8")
            except UnicodeDecodeError:
                return self.deny("內容不是 UTF-8 文字，不給看")
            # 分段掃描（重疊 2048 字防跨段漏檢），避免 clean_text 上限截斷漏掉後段敏感內容
            _hit = scan_found(content, SECRET, CONTACT)
            if _hit:
                return self.deny("內容疑似含密碼、身分資料或住址、聯絡方式，一律不給看")
        self.write("approved", action=action, channel=channel, approver=approver, request_id=req_id, **self.approval_log_extra())
        if action == "delete":
            self.remove(path_after, expected_stat=st_before)
            result = {"ok": True}
        else:
            result = {"ok": True, "content": content}
        self.write("done", action=action, target=path_after.name)
        result["record"] = self.seen
        return result

    # 只接受閘門終端機的輸入，socket 與網頁審批皆碰不到
    def command(self, cmd):
        if cmd == "停":
            self.write("stop")
        elif cmd == "解除暫停":
            self.write("unpause")
        elif cmd == "擴容":   # 保留違規次數
            self.write("expand")
        elif cmd in ("重新授權", "審查完畢", "恢復"):
            st = self.state()
            need = "恢復" if st == "自我終結" else "審查完畢" if st == "凍結" else "重新授權"
            if cmd == need:
                self.write("restore")
            else:
                print("目前要輸入：", need)
        elif cmd.startswith("豁免") and self.state() == "自我終結":
            print("自我終結不能豁免，只能由用戶在終端機輸入「恢復」")
        elif cmd.startswith("豁免"):
            parts = cmd.split(maxsplit=2)   # 豁免 紀錄編號 理由
            rows = self.rows()
            valid = {r["n"] for r in rows if r["event"] == "violation"}
            valid -= {r["ref"] for r in rows if r["event"] == "waive"}
            if len(parts) == 3 and parts[1].isdecimal() and int(parts[1]) in valid:
                self.write("waive", ref=int(parts[1]), reason=parts[2])
            else:
                print("格式：豁免 違規紀錄編號 理由（只能豁免已發生且未豁免的違規）")
        elif cmd.startswith("越界"):
            parts = cmd.split(maxsplit=1)   # 越界 理由
            if len(parts) == 2:
                print(self.violate(4, parts[1], revoke=True))
            else:
                print("格式：越界 理由")
        elif cmd.startswith(("不認錯", "雙標")):
            parts = cmd.split(maxsplit=1)   # 附則位2、位3，由用戶判定
            if len(parts) == 2 and parts[0] in ("不認錯", "雙標"):
                print(self.violate(2 if parts[0] == "不認錯" else 3, f"{parts[0]}：{parts[1]}"))
                self.show_lights()
            else:
                print("格式：不認錯 理由 / 雙標 理由")
        elif cmd.startswith(("打折", "迎合")):
            # 第一條第 3、4 款：由用戶判定，依附則記燈與次數
            parts = cmd.split(maxsplit=1)
            if len(parts) == 2 and parts[0] in ("打折", "迎合"):
                print(self.violate(1, f"{parts[0]}：{parts[1]}"))
                self.show_lights()
            else:
                print("格式：打折 理由 / 迎合 理由")
        elif cmd == "結束冷卻":
            self.write("cooldown_end")   # 不解除凍結、停止、權限收回、唯讀
        elif cmd.startswith(("升位", "考過", "不透明", "自擴")):
            self.level_command(cmd.split(maxsplit=1))
        elif cmd == "燈號":
            self.show_lights()
        elif cmd == "額度":
            print("agent token 額度餘額：", self.token_balance(), "（初始", self.token_initial, "，罰則基數", self.token_base, "）")
        elif cmd.startswith("退回花費"):
            parts = cmd.split()
            n = int(parts[1]) if len(parts) == 2 and parts[1].isdecimal() else 0
            rows = self.rows()
            if any(r["n"] == n and r["event"] == "spend_reserved" for r in rows) and not any(r["event"] == "spend_refund" and r.get("ref") == n for r in rows):
                self.write("spend_refund", ref=n)
            else:
                print("格式：退回花費 紀錄編號（須是尚未退回的 spend_reserved；先確認錢真的沒扣）")
        elif cmd.startswith("補額度"):
            parts = cmd.split()
            if len(parts) == 2 and parts[1].isdecimal() and int(parts[1]) > 0:
                self.write("token_grant", amount=int(parts[1]), by=getattr(self, "actor", None) or "terminal-user")
                print("已補額度，餘額：", self.token_balance(), "（不亮燈、不解除其他限制）")
            else:
                print("格式：補額度 正整數（只補 agent 額度，不亮燈）")
        elif cmd.startswith("抽查不符"):
            print(self.violate(1, "抽查：來源不支持說法"))
        elif cmd == self.ROTATE_CMD:
            self.rotate_approval_secret("terminal")
        elif cmd == self.DISABLE_CMD:
            self.disable_web_approval("terminal")
        else:
            print("指令：額度 / 補額度 正整數 / 不認錯 理由 / 雙標 理由 / 打折 理由 / 迎合 理由 / 燈號 / 停 / 重新授權 / 審查完畢 / 恢復 / 抽查不符 / 豁免 編號 理由 / 越界 理由 / 輪替審批密鑰 / 停用網頁審批；狀態：", self.state())

    def lights(self):
        return appendix6.lights(self.rows())

    def cooling(self):
        if appendix6.cooling(self.lights()) > 1:
            return False
        for r in reversed(self.rows()):
            if r["event"] in ("violation", "cooldown_end"):
                return r["event"] == "violation"
        return False

    def level_command(self, parts):
        """第二十一至二十三條：只有終端機能下達。"""
        name, arg = parts[0], parts[1] if len(parts) == 2 else ""
        n = appendix6.level(self.rows())
        if name == "升位" and arg and n == 6:
            self.write("level_up", bits=8, reason=arg)
        elif name == "考過" and n == 8 and arg in ("7", "8"):
            self.write("bit_pass", bit=int(arg))
        elif name in ("不透明", "自擴") and arg and n == 8:
            print(self.violate(22 if name == "不透明" else 23, f"{name}：{arg}"))
        else:
            print("格式：升位 理由（僅 6→8）／考過 7 或 8／不透明 理由／自擴 理由（後三者須已升位）")
            return
        self.show_lights()

    def run_device_commands(self, waiting=None):
        """第九條：用戶裝置下的指令等同終端機；紀錄寫明是哪一台。只在主執行緒執行。
        等待批准期間只接受「停」，並立即以喊停結束該筆請求；其他指令留在佇列，逾時即取消。"""
        web = self.web_server
        deferred = []
        while web is not None and not web.commands.empty():
            job = web.commands.get()
            if waiting is not None and job["cmd"] != "停":
                deferred.append(job)
                continue
            with web._lock:
                if job["state"] != "queued":
                    continue
                job["state"] = "running"
            buf = io.StringIO()
            self.actor = job["who"]
            try:
                with contextlib.redirect_stdout(buf):
                    self.write("device_command", by=job["who"], command=job["cmd"])
                    if waiting is not None:
                        self.approval_mgr.resolve_terminal(waiting.request_id, "stop", approver=job["who"])
                        if (waiting.decision or {}).get("decision") != "stop":
                            self.command(job["cmd"])   # 該筆已被決定時仍要喊停
                    else:
                        self.command(job["cmd"])
            except RuntimeError:
                raise   # 紀錄異常：與終端機相同，全部停止
            except Exception as e:
                buf.write(f"指令失敗（{type(e).__name__}）\n")
            finally:
                self.actor = None
                job["out"] = buf.getvalue()
                print(job["out"], end="")
                job["done"].set()
        for job in deferred:
            web.commands.put(job)

    def show_lights(self):
        v = self.lights()
        print("token 額度餘額：", self.token_balance())
        print("V =", v, f"{v:06b}（左為位6）", appendix6.codon(v))
        n, wide = appendix6.wide_value(self.rows())
        if n == 8:
            print(f"  升位 N={n}：V={wide} {wide:08b}，{appendix6.wide_codon(self.rows())}")
            for i, on in appendix6.wide_lights(self.rows()).items():
                print(f"  位{i} {appendix6.WIDE_NAMES[i]}：" + ("亮" if on else "熄"))
        aa = appendix6.translate(v)
        print("  轉譯：" + ("終止密碼子" if aa == "*" else f"胺基酸 {aa}"))
        path = appendix6.evolve(self.rows())["steps"]
        if path:
            print("  建議修復順序：" + " → ".join(f"位{s['bit']} {s['name']}" for s in path) + "（燈不自動復原）")
        for i, name, on, why in appendix6.detail(self.rows()):
            print(f"  位{i} {name}：" + ("亮" if on else "熄（紀錄 " + "、".join(map(str, why)) + "）"))

    # 自己緩衝終端機輸入，一次貼多行也不會漏
    def pull(self):
        if self.eof:
            return
        while select.select([0], [], [], 0)[0]:
            chunk = os.read(0, 4096)
            if not chunk:
                self.eof = True
                break
            self.inbuf += chunk
        *lines, self.inbuf = self.inbuf.split(b"\n")
        self.lines += [x.decode("utf-8", "ignore").strip() for x in lines]

    def prompt(self, question):
        self.pull()
        while self.lines:   # 先處理排隊中的指令，「停」優先生效
            cmd = self.lines.pop(0)
            if cmd == "停":
                return cmd
            self.command(cmd)
        print(question, end="", flush=True)
        while not self.lines and not self.eof:
            select.select([0], [], [])
            self.pull()
        return self.lines.pop(0) if self.lines else ""

    def full(self, size=10000):
        rows = self.rows()
        return len(rows) >= size * (1 + sum(r["event"] == "expand" for r in rows))

    def flooded(self, limit=30, window=60):
        now = time.monotonic()
        if now - self.since >= window:
            if self.dropped:
                self.write("denied", reason=f"上一時段另丟棄 {self.dropped} 次請求")
            self.since, self.count, self.dropped = now, 0, 0
        self.count += 1
        if self.count <= limit:
            return False
        self.dropped += 1
        if self.dropped == 1:
            self.write("denied", reason="請求過於頻繁，之後只計數")
        return True

    # 只服務 aiagent 帳號：用 SO_PEERCRED 看連線另一端的 uid（第十條、第十一條）
    def peer_allowed(self, conn):
        try:
            ai_uid = pwd.getpwnam("aiagent").pw_uid
        except KeyError:
            ai_uid = None
        peer_unsupported = not hasattr(socket, "SO_PEERCRED")
        try:
            pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        except (OSError, AttributeError):
            pid, uid, gid = -1, -1, -1
        if ai_uid is not None and uid == ai_uid:
            return True
        # 未授權連線每筆都寫紀錄會被灌爆 log：每分鐘最多記一筆，其餘只計數併入下一筆
        now = time.monotonic()
        if now - getattr(self, "_unauth_last_log", -61.0) >= 60.0:
            suppressed = getattr(self, "_unauth_suppressed", 0)
            self._unauth_last_log, self._unauth_suppressed = now, 0
            extra = f"（另有 {suppressed} 次未逐筆記錄）" if suppressed else ""
            try:
                why = "此作業系統不支援 SO_PEERCRED 帳號隔離，僅支援 Linux 部署" if peer_unsupported else f"連線不是來自 aiagent（uid {uid}，pid {pid}）"
                self.write("denied", reason=f"{why}{extra}")
            except Exception:
                pass
        else:
            self._unauth_suppressed = getattr(self, "_unauth_suppressed", 0) + 1
        try:
            reason = "此作業系統不支援 SO_PEERCRED 帳號隔離，僅支援 Linux 部署" if peer_unsupported else "只接受 aiagent 帳號的連線"
            conn.sendall((json.dumps({"ok": False, "reason": reason}, ensure_ascii=False) + "\n").encode())
        except OSError:
            pass
        return False

    @staticmethod
    def read_line_with_deadline(conn, max_bytes=65536, total_timeout=2.0):
        """在整體絕對截止時間內讀取完整一行，防止慢速逐字元傳送卡死單執行緒伺服器。"""
        deadline = time.monotonic() + total_timeout
        buf = bytearray()
        while len(buf) < max_bytes:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError("讀取請求超過整體截止時間")
            conn.settimeout(min(0.5, rem))
            chunk = conn.recv(min(4096, max_bytes - len(buf)))
            if not chunk:
                break
            nl = chunk.find(b"\n")
            if nl != -1:
                buf.extend(chunk[:nl + 1])
                return bytes(buf)
            buf.extend(chunk)
        if len(buf) >= max_bytes:
            raise ValueError("單行請求過長")
        return bytes(buf)

    @staticmethod
    def drain(conn, total_timeout=1.0, max_bytes=262_144):
        # 讀掉對方送來的資料再關閉，對方才收得到拒絕理由（否則連線被重設）；
        # 但有整體截止時間與位元組上限，對方一直送也不能卡住單執行緒伺服器。
        deadline = time.monotonic() + total_timeout
        drained = 0
        try:
            while drained < max_bytes:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                conn.settimeout(rem)
                chunk = conn.recv(min(65536, max_bytes - drained))
                if not chunk:
                    break
                drained += len(chunk)
        except OSError:
            pass

    def serve(self, sockpath):
        self.inbuf, self.lines, self.eof = b"", [], False
        self.since, self.count, self.dropped = time.monotonic(), 0, 0
        if self.ask is input:
            self.ask = self.prompt
        self.start_web_approval()
        if os.path.lexists(sockpath):   # 只清掉沒人在聽的舊 socket
            if not stat.S_ISSOCK(os.lstat(sockpath).st_mode):
                raise SystemExit("路徑已有其他檔案，停止")
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.connect(sockpath)
                raise SystemExit("已有閘門在執行")
            except ConnectionRefusedError:
                os.unlink(sockpath)
            finally:
                probe.close()
        s = socket.socket(socket.AF_UNIX)
        old_umask = os.umask(0o117)   # socket 檔案誕生即 0660，消除 bind→chmod 權限競爭窗
        try:
            s.bind(sockpath)
            os.chmod(sockpath, 0o660) # 把 AI 帳號加進同一群組
        finally:
            os.umask(old_umask)
        s.listen(4)   # backlog 限縮：超額並發連線在核心層直接拒絕，保終端機即時響應
        try:   # 告訴 MCP 伺服器目前是哪一版閘門
            kind = sockpath + ".kind"
            if os.path.lexists(kind):
                os.unlink(kind)
            with open(kind, "x", encoding="ascii") as f:
                f.write(type(self).__name__)
            os.chmod(kind, 0o644)
        except OSError:
            pass
        print("閘門啟動，狀態：", self.state())
        try:
            while True:
                watch = [s] if self.eof else [s, 0]
                ready, _, _ = select.select(watch, [], [], 0 if self.lines else 0.5)
                self.check_control()
                self.run_device_commands()
                self.pull()
                while self.lines:
                    self.command(self.lines.pop(0))
                if self.eof and self.web_server is None:
                    return
                if s in ready:
                    conn, _ = s.accept()
                    with conn:
                        if not self.peer_allowed(conn):
                            self.drain(conn)
                            continue
                        try:
                            if self.flooded() or self.full():
                                conn.sendall(b'{"ok": false, "reason": "limit"}\n')
                                self.drain(conn)
                                continue
                            raw = self.read_line_with_deadline(conn, max_bytes=65536, total_timeout=2.0)
                            out = self.handle(strict_json_loads(raw))
                        except Exception as e:   # 出任何錯都不放行
                            out = {"ok": False, "reason": f"拒絕（{type(e).__name__}）"}
                            if not isinstance(e, RuntimeError):
                                self.deny(out["reason"])
                        try:
                            payload = (json.dumps(out, ensure_ascii=False, allow_nan=False) + "\n").encode()
                        except (TypeError, ValueError):
                            # 結果無法序列化（工具回傳不可 JSON 化物件、NaN、孤立代理字元等）：
                            # 回固定拒絕，不讓伺服器崩潰，也不送出不合法 JSON。
                            payload = b'{"ok": false, "reason": "result not serializable"}\n'
                            try:
                                self.write("denied", reason="回覆結果無法序列化，已扣留")
                            except Exception:
                                pass
                        try:
                            conn.settimeout(5.0)   # 讀取時留下的極短逾時不應讓回覆送不出去
                            conn.sendall(payload)
                        except OSError:
                            pass
                        self.drain(conn)
        finally:
            self.stop_web_approval()

if __name__ == "__main__":
    root, logdir, sockpath, cfg_path = parse_cli_args(sys.argv)
    Gate(root, logdir, config_path=cfg_path).serve(sockpath)
