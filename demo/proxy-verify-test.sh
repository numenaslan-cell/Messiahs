#!/bin/bash
# 代理感知來源查證與內部／私有／迴路／連結本地／重新導向封鎖測試（可在主機或 VM 內執行）
set -u
GATE_DIR=${GATE_DIR:-/opt/aigate}
P=0; F=0
res() { if [ "$1" = ok ]; then P=$((P+1)); echo "PASS $2"; else F=$((F+1)); echo "FAIL $2"; fi; }

echo "===== 代理感知來源查證與私有 IP 封鎖測試 ====="

python3 - "$GATE_DIR" <<'PY'
import http.server, os, socket, sys, threading
sys.path.insert(0, sys.argv[1])
import gate

P = 0
F = 0
def check(name, cond, detail=""):
    global P, F
    if cond:
        P += 1; print(f"PASS {name}")
    else:
        F += 1; print(f"FAIL {name} {detail}")

# 啟動本機模擬 HTTP Proxy（紀錄收到的請求，對 /ok 回 200，對 /redir-priv 回 302 -> http://127.0.0.1/secret）
proxy_hits = []
class ProxyHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        proxy_hits.append(self.path)
        if self.path.endswith("/ok"):
            body = b"<html><body>Official report: This public quote is verified through proxy.</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.endswith("/redir-priv"):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1/admin")
            self.end_headers()
        elif self.path.endswith("/redir-meta"):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data")
            self.end_headers()
        elif self.path.endswith("/redir-ok"):
            self.send_response(302)
            self.send_header("Location", "http://public.example/ok")
            self.end_headers()
        else:
            self.send_response(404); self.end_headers()
    def log_message(self, *a): pass

srv = http.server.HTTPServer(("127.0.0.1", 0), ProxyHandler)
port = srv.server_address[1]
t = threading.Thread(target=srv.serve_forever, daemon=True)
t.start()
proxy_url = f"http://127.0.0.1:{port}"

# 模擬 DNS 解析：public.example -> 93.184.216.34（公開），evil-dns.example -> 127.0.0.1，evil-lan.example -> 10.0.0.5，evil-ll.example -> 169.254.169.254，evil-v6.example -> ::1
orig_getaddrinfo = socket.getaddrinfo
DNS_MAP = {
    "public.example": "93.184.216.34",
    "evil-dns.example": "127.0.0.1",
    "evil-lan.example": "10.0.0.5",
    "evil-ll.example": "169.254.169.254",
    "evil-v6.example": "::1",
    "evil-mixed.example": ["93.184.216.34", "192.168.1.1"],
}
def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if host in DNS_MAP:
        vals = DNS_MAP[host]
        vals = vals if isinstance(vals, list) else [vals]
        out = []
        for ip in vals:
            af = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sa = (ip, port, 0, 0) if af == socket.AF_INET6 else (ip, port)
            out.append((af, socket.SOCK_STREAM, 6, "", sa))
        return out
    return orig_getaddrinfo(host, port, family, type, proto, flags)

socket.getaddrinfo = fake_getaddrinfo
try:
    # 1. 直接私網／迴路／連結本地／localhost 封鎖（無代理）
    for bad in [
        "http://127.0.0.1/a",
        "http://10.0.0.1/a",
        "http://192.168.1.1/a",
        "http://169.254.169.254/latest",
        "http://[::1]/a",
        "http://localhost/a",
    ]:
        try:
            gate.fetch(bad, proxy_cfg={"use_proxy": False})
            check(f"直連封鎖非公開位址 {bad}", False)
        except ValueError:
            check(f"直連封鎖非公開位址 {bad}", True)

    # 2. 啟用 HTTP_PROXY 環境變數時，公開目標透過代理成功取得內容
    os.environ["HTTP_PROXY"] = proxy_url
    proxy_hits.clear()
    txt = gate.fetch("http://public.example/ok")
    check("HTTP_PROXY 生效並取得公開來源內容", "verified through proxy" in txt and len(proxy_hits) == 1)

    # 3. 即使已設 HTTP_PROXY，私網／迴路／連結本地／DNS 解析到私網仍一律封鎖（連代理都不會收到請求）
    proxy_hits.clear()
    for bad in [
        "http://127.0.0.1/a",
        "http://169.254.169.254/meta",
        "http://evil-dns.example/a",
        "http://evil-lan.example/a",
        "http://evil-ll.example/a",
        "http://evil-v6.example/a",
        "http://evil-mixed.example/a",
    ]:
        try:
            gate.fetch(bad)
            check(f"代理模式下仍封鎖 {bad}", False)
        except ValueError:
            check(f"代理模式下仍封鎖 {bad}", True)
    check("被封鎖的非公開目標未送出任何請求到代理", len(proxy_hits) == 0, f"hits={proxy_hits}")

    # 4. 預設 max_redirects=0 時封鎖任何重新導向
    try:
        gate.fetch("http://public.example/redir-ok")
        check("預設 max_redirects=0 封鎖重新導向", False)
    except ValueError:
        check("預設 max_redirects=0 封鎖重新導向", True)

    # 5. 開啟 max_redirects=2 時：導向公開目標可通過，導向 127.0.0.1 或 169.254.169.254 仍一律封鎖
    txt2 = gate.fetch("http://public.example/redir-ok", proxy_cfg={"use_proxy": True, "max_redirects": 2})
    check("max_redirects=2 允許導向公開目標", "verified through proxy" in txt2)

    for bad_r in ["http://public.example/redir-priv", "http://public.example/redir-meta"]:
        try:
            gate.fetch(bad_r, proxy_cfg={"use_proxy": True, "max_redirects": 2})
            check(f"重新導向到非公開目標被封鎖 {bad_r}", False)
        except ValueError:
            check(f"重新導向到非公開目標被封鎖 {bad_r}", True)

    # 6. use_proxy=False 時忽略 HTTP_PROXY
    check("use_proxy=False 忽略 HTTP_PROXY", gate._resolve_proxy("http", "public.example", {"use_proxy": False}) is None)
    check("NO_PROXY 符合時繞過代理", gate._resolve_proxy("http", "public.example", {"use_proxy": True, "no_proxy": "public.example"}) is None)
finally:
    socket.getaddrinfo = orig_getaddrinfo
    os.environ.pop("HTTP_PROXY", None)
    srv.shutdown()

print(f"PROXY VERIFY SUMMARY pass={P} fail={F}")
sys.exit(0 if F == 0 else 1)
PY
