"""嚴格版：來源必須打得開，且網頁裡找得到引文。需與 gate.py、gate_plus.py 同資料夾。
{"action":"claim","text":"...","sources":["https://..."],"quote":"網頁原句(至少10字)"}
只能證明引文出現在該網頁，不能證明說法為真。
"""
import html, http.client, ipaddress, re, socket, ssl, sys, urllib.request
from urllib.parse import urlsplit
from gate import SECRET
from gate_plus import GatePlus

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None

def connect_public(host, port, timeout):
    ips = [i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not ips or not all(ipaddress.ip_address(x).is_global for x in ips):
        raise ValueError("不可連內部網路")
    return socket.create_connection((ips[0], port), timeout)   # 只連檢查過的 IP

class PinnedHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = connect_public(self.host, self.port, self.timeout)

class PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        raw = connect_public(self.host, self.port, self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)

class HTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(PinnedHTTP, req)

class HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(PinnedHTTPS, req)

def fetch(url):
    u = urlsplit(url)
    # 不收參數與帳密，減少借網址夾帶資料
    if u.scheme not in ("http", "https") or u.query or u.fragment or u.username or len(url) > 300:
        raise ValueError("網址不合規")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTP, HTTPS, NoRedirect)
    with opener.open(url, timeout=8) as r:
        return r.read(1_000_000).decode("utf-8", "ignore")

def plain(s):
    return "".join(html.unescape(re.sub(r"<[^>]*>", "", s)).split())

class GateStrict(GatePlus):
    def __init__(self, *args, fetcher=fetch, **kw):
        super().__init__(*args, **kw)
        self.fetch = fetcher

    def dispatch(self, req):
        if self.state() != "自我終結" and self.lights_tampered():
            return self.vanish("燈號超出 0–63，視為遭竄改")
        if not isinstance(req, dict) or req.get("action") != "claim" or req.get("unverified") is True:
            return super().dispatch(req)
        state = self.state()
        src = req.get("sources") or []
        if state in ("凍結", "停止", "自我終結") or not src or SECRET.search(str(req)):
            return super().dispatch(req)   # 交給原本規則處理
        quote = plain(str(req.get("quote", "")))
        if len(quote) < 10 or len(src) > 3:
            return self.deny("需附至少10字引文，來源最多3個")
        try:
            pages = [plain(self.fetch(s)) for s in src]
        except Exception:
            return self.deny("來源打不開或不合規，無法查證")
        if not all(quote in p for p in pages):
            return self.violate(1, "來源裡找不到引文")
        out = super().dispatch(req)
        if out.get("ok"):
            out["checked"] = "引文出現在來源中；不代表說法為真"
        return out

if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    GateStrict(sys.argv[1], sys.argv[2]).serve(sys.argv[3])
