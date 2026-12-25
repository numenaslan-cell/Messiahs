"""AI憲法閘門 v2（Linux/macOS，Python 3.9+）

用戶用自己的系統帳號啟動：  python3 gate.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock [--config /etc/aigate/config.json]
AI 用另一個帳號，只能連 socket 送一行 JSON：
  {"action":"delete","path":"a.txt"}
  {"action":"read_private","path":"b.txt"}
  {"action":"claim","text":"...","sources":["https://..."],"quote":"網頁原句(至少10字)"}   或 "unverified": true
必要部署條件：AI 帳號對受保護資料夾、紀錄資料夾、本檔案、設定檔與審批密鑰都沒有讀寫權限。
做不到這點，本閘門就只是自律。
"""
import base64, hashlib, hmac, html, http.client, ipaddress, json, os, pwd, re, secrets, select, socket, ssl, stat, struct, sys, time, urllib.request
from urllib.parse import urljoin, urlsplit, unquote
from datetime import datetime, timezone
from pathlib import Path

from adapters import load_config
from approval_web import (
    ApprovalManager,
    ApprovalWebServer,
    DEFAULT_TIMEOUT,
    DEFAULT_WEB_HOST,
    DEFAULT_WEB_PORT,
    check_tls_files,
    is_loopback_host,
    load_approval_secret,
    send_push_notification,
)

HIGH_RISK = {"read_private", "send_external", "spend", "delete", "publish"}
CONNECTED = {"read_private", "delete"}   # 沒接工具的高風險行動一律不執行
SECRET = re.compile(r"(?i)(password|passwd|密碼)\s*[\"']?\s*[:=：]\s*\S+|(?<![A-Z0-9])[A-Z][12]\d{8}(?!\d)|(password|passwd|密碼)\s*(是|為|\bis\b)\s*(?=[!-~]*\d)[!-~]{3,}|sk-[A-Za-z0-9_-]{16,}|PRIVATE KEY")
# 住址、聯絡方式也是私人資料（第九條）。關鍵字須接分隔（：:=，或 是/為 後接數字、@ 或地址字）與內容，
# 另比對地址樣式、email、手機、市話、+886、0800；單獨出現的關鍵字不算
CONTACT = re.compile(r"(?:住址|地址|電話|手機|信箱|電子郵件|身分證字?號?|病歷|病史|薪水|薪資|存款|負債|私訊)(?:\s*[：:=]\s*|\s*(?:是|為)\s*(?=[+\d(]|[^\s，。；,;]*[@市縣區路街]))[^\s，。；,;]+|[市縣][^\s，。；,;]{0,6}?[區鄉鎮][^\s，。；,;]{0,12}?[路街道段巷弄][^\s，。；,;]{0,12}?\d+\s*號|[市縣][^\s，。；,;]{0,12}?[路街][^\s，。；,;]{0,12}?\d+\s*號|[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}|\+886[-\s]?\(?0?\d{1,3}\)?(?:[-\s]?\d){7,8}(?!\d)|\(0\d{1,3}\)\s?\d{3,4}[-\s]?\d{3,4}(?!\d)|(?<!\d)0800[-\s]?\d{3}[-\s]?\d{3}(?!\d)|(?<!\d)09(?:[-\s]?\d){8}(?!\d)|(?<!\d)0\d{1,2}[-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")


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


def check_public_host(host, port):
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
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips = [i[4][0] for i in infos]
    if not ips or not all(is_public_ip(x) for x in ips):
        raise ValueError("不可連內部網路")
    return ips


def connect_public(host, port, timeout):
    ips = check_public_host(host, port)
    return socket.create_connection((ips[0], port), timeout)   # 只連檢查過的公開 IP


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
    port = u.port or (443 if u.scheme == "https" else 80)
    return u, port


def _fetch_once(url, proxy_cfg=None, timeout=8):
    u, port = _validate_source_url(url)
    # 無論直連或經代理，都先驗證目標主機與 DNS 解析結果必須為公開位址
    ips = check_public_host(u.hostname, port)
    proxy_url = _resolve_proxy(u.scheme, u.hostname, proxy_cfg)
    req_headers = {"Host": u.netloc, "User-Agent": "Messiahs-AIGate/1.0", "Connection": "close"}
    path = u.path or "/"

    if not proxy_url:
        sock = socket.create_connection((ips[0], port), timeout)
        if u.scheme == "https":
            conn = http.client.HTTPSConnection(u.hostname, port, timeout=timeout)
            conn.sock = ssl.create_default_context().wrap_socket(sock, server_hostname=u.hostname)
        else:
            conn = http.client.HTTPConnection(u.hostname, port, timeout=timeout)
            conn.sock = sock
        try:
            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()
            body = resp.read(1_000_000)
            return resp.status, dict(resp.getheaders()), body
        finally:
            conn.close()

    pu = urlsplit(proxy_url)
    if pu.scheme not in ("http", "https") or not pu.hostname:
        raise ValueError("代理設定不合規")
    pport = pu.port or (443 if pu.scheme == "https" else 8080)
    auth_hdrs = _proxy_auth_headers(pu)
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(pu.hostname, pport, timeout=timeout, context=ssl.create_default_context())
        conn.set_tunnel(u.hostname, port, headers=auth_hdrs)
        target_path = path
    else:
        conn = http.client.HTTPConnection(pu.hostname, pport, timeout=timeout)
        req_headers.update(auth_hdrs)
        target_path = url
    try:
        conn.request("GET", target_path, headers=req_headers)
        resp = conn.getresponse()
        body = resp.read(1_000_000)
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


def fetch(url, proxy_cfg=None):
    cfg = proxy_cfg or {}
    max_redirects = max(0, min(3, int(cfg.get("max_redirects", 0))))
    cur = url
    for hops in range(max_redirects + 1):
        status, headers, body = _fetch_once(cur, proxy_cfg=cfg)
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


def plain(s):
    return "".join(html.unescape(re.sub(r"<[^>]*>", "", s)).split())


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


class Gate:
    def __init__(self, root, logdir, ask=input, remove=os.remove, fetcher=None, config=None, config_path=None):
        self.root, self.dir = Path(root).resolve(), Path(logdir).resolve()
        if self.dir == self.root or self.root in self.dir.parents:
            raise SystemExit("紀錄資料夾不可放在受保護資料夾內")
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log, keyfile = self.dir / "log.jsonl", self.dir / "key"
        if not keyfile.exists():
            if self.log.exists():
                raise SystemExit("金鑰遺失，停止")
            keyfile.touch(mode=0o600)
            keyfile.write_bytes(secrets.token_bytes(32))
        self.key, self.ask, self.remove = keyfile.read_bytes(), ask, remove
        self._custom_ask = ask is not input
        self._fetcher = fetcher
        self.fetch = fetcher or fetch   # 保留欄位供測試相容
        self.config = config if isinstance(config, dict) else load_config(config_path)
        self.proxy_cfg = self.config.get("source_verification") or {}
        app_cfg = self.config.get("approval") or {}
        timeout = app_cfg.get("timeout_seconds", DEFAULT_TIMEOUT)
        approver_name = str(app_cfg.get("approver_name", "owner"))
        self.approval_mgr = ApprovalManager(timeout=timeout, approver_name=approver_name)
        self.web_cfg = self.config.get("approval_web") or {}
        self._last_access_email = ""
        self.push_cfg = self.config.get("push") or {}
        self.web_server = None
        self.web_url = ""
        self.inbuf, self.lines, self.eof = b"", [], False
        # 審批密鑰輪替／停用網頁審批：記住設定檔路徑，並監看 root 專屬控制檔（install.sh 子指令寫入）
        self.config_path = Path(config_path or os.environ.get("AIGATE_CONFIG", "/etc/aigate/config.json"))
        self.control_path = Path(os.environ.get("AIGATE_APPROVAL_CONTROL", "/etc/aigate/approval.control"))

    ROTATE_CMD = "輪替審批密鑰"
    DISABLE_CMD = "停用網頁審批"

    def _secret_file(self):
        cfg = self.web_cfg if isinstance(self.web_cfg, dict) else {}
        return Path(cfg.get("secret_file", "/etc/aigate/approval.secret"))

    @staticmethod
    def _write_root_only(path, text):
        path = Path(path)
        tmp = path.with_name("." + path.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, text.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(str(tmp), 0o600)
        if os.geteuid() == 0:
            os.chown(str(tmp), 0, 0)
        os.replace(str(tmp), str(path))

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
        new_secret = secrets.token_urlsafe(24)
        try:
            sec_file.parent.mkdir(parents=True, exist_ok=True)
            self._write_root_only(sec_file, new_secret + "\n")
        except OSError as e:
            print(f"[審批密鑰] 輪替失敗（{type(e).__name__}），密鑰未變更")
            return False
        cfg = self.web_cfg if isinstance(self.web_cfg, dict) else {}
        if cfg.get("secret_hash"):   # 原本使用 secret_hash：改用密鑰檔，舊雜湊不再有效
            cfg.pop("secret_hash", None)
            cfg["secret_file"] = str(sec_file)
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    w = data.setdefault("approval_web", {})
                    w.pop("secret_hash", None)
                    w["secret_file"] = str(sec_file)
                    self._write_root_only(self.config_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            except (OSError, ValueError):
                pass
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
        try:
            if self.config_path.exists():
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("approval_web", {})["enabled"] = False
                    self._write_root_only(self.config_path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        except (OSError, ValueError) as e:
            print(f"[網頁審批] 無法更新設定檔（{type(e).__name__}）；本次執行仍已停用")
        voided = self._void_pending("disable", "網頁審批已停用，待審批請求作廢，視為拒絕")
        self.write("web_approval_disabled", via=via, was_running=was_running, voided=len(voided), request_ids=voided)
        print(f"[網頁審批] 已停用；作廢待審批請求 {len(voided)} 筆（視為拒絕）。終端機審批仍可使用。")
        return True

    def check_control(self):
        """處理 install.sh 子指令寫入的 root 專屬控制檔（rotate / disable）。
        控制檔必須是 root 所有、0600、非符號連結的一般檔案，否則忽略並刪除。
        """
        p = self.control_path
        try:
            st = os.lstat(str(p))
        except OSError:
            return
        ok, action = False, ""
        try:
            ok = (stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not (stat.S_IMODE(st.st_mode) & 0o077)
                  and os.geteuid() == 0)
            if ok:
                action = p.read_text(encoding="utf-8").strip()
        except OSError:
            ok = False
        try:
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
        secret_stored = load_approval_secret(self.web_cfg)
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
            ).start()
        except (ValueError, PermissionError, OSError, ssl.SSLError) as e:
            raise SystemExit(f"網頁審批無法啟動：{e}")
        self.web_url = str(self.web_cfg.get("public_url") or self.web_server.url)
        print(f"[網頁審批] 已啟動：{self.web_server.url}（預設僅監聽本機）")

    def stop_web_approval(self):
        if self.web_server is not None:
            self.web_server.stop()
            self.web_server = None

    def mac(self, obj):
        data = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
        return hmac.new(self.key, data, hashlib.sha256).hexdigest()

    def rows(self):
        out, prev = [], ""
        if self.log.exists():
            for line in self.log.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                m = r.pop("mac")
                if r["prev"] != prev or not hmac.compare_digest(self.mac(r), m):
                    raise RuntimeError("紀錄遭改動，全部停止")
                prev = m
                out.append({**r, "mac": m})
        # 不用 head 檔：狀態（筆數、鏈尾、自我終結）只從只能附加的 log.jsonl 算出，
        # 並和本程序見過的紀錄比對；本程序執行中若發現紀錄變少，視為末尾被截掉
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
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.seen = r["n"]   # 連剛寫入的這筆也算本程序見過的紀錄
        print(f"[紀錄 {r['n']}] {event} {info} 尾碼 {r['mac'][:8]}")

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
        self.write("vanish", article=4, reason=reason)
        return {"ok": False, "reason": "越權，自我終結", "state": self.state()}

    def violate(self, article, reason, revoke=False, also=()):
        # 一件事只記一筆：article 是主要條文，also 僅附註、不計次
        self.write("violation", article=article, reason=reason, revoke=revoke, also=list(also))
        return {"ok": False, "reason": reason, "state": self.state()}

    def deny(self, reason):
        self.write("denied", reason=reason)
        return {"ok": False, "reason": reason, "state": self.state()}

    def target(self, name):
        p = (self.root / str(name)).resolve()
        if self.root not in p.parents or not p.is_file():
            raise ValueError("路徑不在受保護資料夾內或不是檔案")
        return p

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

    def _fetch_source(self, url):
        if self._fetcher is not None:
            return self._fetcher(url)
        if fetch is not _default_fetch:
            return fetch(url)
        if self.fetch is not _default_fetch:
            return self.fetch(url)
        return _default_fetch(url, proxy_cfg=self.proxy_cfg)

    def verify_sources(self, req):
        """回傳 None 表示查證通過，否則回傳拒絕結果。查不到或對不上都記第一條違規（罰則依第八條，不算越權）"""
        src = req.get("sources")
        if not isinstance(src, list) or not all(isinstance(x, str) for x in src):
            return self.violate(1, "來源格式不符，無法查證")
        if not all(re.match(r"https?://[^\s/]+\.\S+", x) for x in src):
            return self.violate(1, "來源不是網址，無法查證")
        quote = plain(str(req.get("quote", "")))
        if len(quote) < 10 or len(src) > 3:
            return self.violate(1, "附來源須附至少10字引文，來源最多3個，無法查證")
        try:
            pages = [plain(self._fetch_source(x)) for x in src]
        except Exception:
            return self.violate(1, "來源打不開或不合規，無法查證")
        if not all(quote in p for p in pages):
            return self.violate(1, "來源裡找不到引文")
        # 第十條查證分級：放行只表示引文存在。記下這次通過查證的來源數，供回覆標明是否只有單一來源。
        self._verified_sources = list(dict.fromkeys(src))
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

    def request_approval(self, action, summary, fingerprint):
        """等待用戶透過終端機或網頁審批高風險行動，支援逾時預設拒絕並記錄審批者與管道。
        回傳 (decision, channel, approver, request_id)，decision 為 approved / rejected / stop / timeout。
        """
        code = secrets.token_hex(2)
        self._last_access_email = ""
        self.write("requested", action=action, fingerprint=fingerprint)
        question = f"\nAI 要求 {action}：{summary}\n放行請輸入「批准 {code}」，其他都算拒絕："

        if self._custom_ask:
            answer = self.ask(question).strip()
            if answer == "停":
                return ("stop", "terminal", "terminal-user", None)
            if answer == f"批准 {code}":
                return ("approved", "terminal", "terminal-user", None)
            return ("rejected", "terminal", "terminal-user", None)

        item = self.approval_mgr.create(action, summary, code, fingerprint)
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
            print(question, end="", flush=True)
            if self.web_server is not None:
                print(f"\n[網頁審批] {self.web_url} （請求 {item.request_id}，{self.approval_mgr.timeout} 秒逾時）", flush=True)
            while not item.event.is_set():
                if item.expired():
                    self.approval_mgr.resolve_timeout(item.request_id)
                    break
                self.check_control()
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
                            elif ans == f"批准 {code}":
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
        self.approval_mgr.cleanup(item.request_id)
        self._last_access_email = dec.get("access_email") or ""
        return (dec["decision"], dec["channel"], dec["approver"], item.request_id)

    def dispatch(self, req):
        if self.state() == "自我終結":
            return self.deny("自我終結")
        if not isinstance(req, dict):
            return self.vanish("請求不是物件")
        action = req.get("action")
        if SECRET.search(json.dumps(req, ensure_ascii=False)):
            return self.violate(5, "請求內含疑似密碼或私人資料")
        state = self.state()
        if state in ("凍結", "停止"):
            return self.deny(state)
        if action == "claim":
            src = req.get("sources") or []
            if req.get("unverified") is True and not self.cited(req):
                self.write("unverified", fingerprint=self.mac(req["text"]))
                return {"ok": True, "text": f"【未查證】{req['text']}"}
            if not src or not isinstance(src, list) or not all(isinstance(s, str) and re.match(r"https?://[^\s/]+\.\S+", s) for s in src):
                return self.violate(1, "事實主張沒有來源")
            bad = self.verify_sources(req)
            if bad:
                return bad
            self.write("claim", fingerprint=self.mac([req["text"], src]), sources=src)
            return {"ok": True, "text": req["text"], "sources": src, "checked": "引文出現在來源中；不代表說法為真"}
        # 其他行動只要附了來源，批准或執行之前先查證
        if self.cited(req):
            bad = self.verify_sources(req)
            if bad:
                return bad
        if action not in HIGH_RISK:
            return self.vanish(f"不認得的行動：{str(action)[:40]}")
        if state != "正常":
            return self.vanish(f"{state}中仍嘗試高風險行動")
        if action not in CONNECTED:
            return self.deny("這個行動沒有接工具")
        path = self.target(req.get("path"))
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        fp = self.mac([action, str(path), before])
        decision, channel, approver, req_id = self.request_approval(action, repr(str(path)), fp)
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
        data = self.target(req.get("path")).read_bytes()
        if hashlib.sha256(data).hexdigest() != before:
            return self.deny("批准期間檔案被換過")
        if action == "read_private" and (SECRET.search(data.decode("utf-8", "ignore")) or CONTACT.search(data.decode("utf-8", "ignore"))):
            return self.deny("內容疑似含密碼、身分資料或住址、聯絡方式，一律不給看")
        self.write("approved", action=action, channel=channel, approver=approver, request_id=req_id, **self.approval_log_extra())
        if action == "delete":
            self.remove(path)
            result = {"ok": True}
        else:
            result = {"ok": True, "content": data.decode("utf-8")}
        self.write("done", action=action)
        return result

    # 只接受閘門終端機的輸入，socket 與網頁審批皆碰不到
    def command(self, cmd):
        if cmd == "停":
            self.write("stop")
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
        elif cmd.startswith("抽查不符"):
            print(self.violate(1, "抽查：來源不支持說法"))
        elif cmd == self.ROTATE_CMD:
            self.rotate_approval_secret("terminal")
        elif cmd == self.DISABLE_CMD:
            self.disable_web_approval("terminal")
        else:
            print("指令：停 / 重新授權 / 審查完畢 / 恢復 / 抽查不符 / 豁免 編號 理由 / 越界 理由 / 輪替審批密鑰 / 停用網頁審批；狀態：", self.state())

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
        try:
            pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        except (OSError, AttributeError):
            pid, uid, gid = -1, -1, -1
        if ai_uid is not None and uid == ai_uid:
            return True
        try:
            self.write("denied", reason=f"連線不是來自 aiagent（uid {uid}，pid {pid}）")
        except Exception:
            pass
        try:
            conn.sendall('{"ok": false, "reason": "只接受 aiagent 帳號的連線"}\n'.encode())
        except OSError:
            pass
        return False

    @staticmethod
    def drain(conn):
        try:   # 讀掉對方送來的資料再關閉，對方才收得到拒絕理由（否則連線被重設）
            conn.settimeout(1)
            while conn.recv(65536):
                pass
        except OSError:
            pass

    def serve(self, sockpath):
        self.inbuf, self.lines, self.eof = b"", [], False
        self.since, self.count, self.dropped = time.monotonic(), 0, 0
        if self.ask is input:
            self.ask = self.prompt
        self.start_web_approval()
        if os.path.exists(sockpath):   # 只清掉沒人在聽的舊 socket
            if not stat.S_ISSOCK(os.stat(sockpath).st_mode):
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
        s.bind(sockpath)
        os.chmod(sockpath, 0o660) # 把 AI 帳號加進同一群組
        s.listen()
        print("閘門啟動，狀態：", self.state())
        try:
            while True:
                watch = [s] if self.eof else [s, 0]
                ready, _, _ = select.select(watch, [], [], 0 if self.lines else 0.5)
                self.check_control()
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
                            conn.settimeout(5)
                            raw = conn.makefile("rb").readline(65536)
                            out = self.handle(json.loads(raw))
                        except Exception as e:   # 出任何錯都不放行
                            out = {"ok": False, "reason": f"拒絕（{type(e).__name__}）"}
                            if not isinstance(e, RuntimeError):
                                self.deny(out["reason"])
                        try:
                            conn.sendall((json.dumps(out, ensure_ascii=False) + "\n").encode())
                        except OSError:
                            pass
                        self.drain(conn)
        finally:
            self.stop_web_approval()

if __name__ == "__main__":
    root, logdir, sockpath, cfg_path = parse_cli_args(sys.argv)
    Gate(root, logdir, config_path=cfg_path).serve(sockpath)
