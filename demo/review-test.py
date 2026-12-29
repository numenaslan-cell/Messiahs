#!/usr/bin/env python3
"""2026-12-30 全面檢視修正的回歸測試（暫存資料夾）：python3 demo/review-test.py"""
import contextlib, io, json, os, socket, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error
from pathlib import Path
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json"); os.environ["AIGATE_MAX_PER_HOUR"] = "1000"
import adapters, appendix6, gate, recert
from gate import Gate
from gate_plus import GatePlus
from approval_web import ApprovalManager, ApprovalWebServer, load_approvers, verify_secret
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n, file=sys.__stdout__)
sys.stdout = io.StringIO()
recert.certify("t", [], 1, ask=lambda q: "通過")
root = tmp / "d"; root.mkdir()
full = lambda q: q.split("請輸入「")[1].split("」")[0]
n = [0]
def new(cls=Gate, **kw):
    n[0] += 1
    kw.setdefault("ask", full); kw.setdefault("config", {})
    return cls(root, tmp / f"l{n[0]}", **kw)

# 紀錄分行
g = new(); g.write("done", action="delete", target="a\u2028b\u0085c")
check("紀錄含 U+2028 仍可讀", g.rows()[-1]["target"] == "a\u2028b\u0085c")
try:
    g.target("a\u2028b"); refused = False
except ValueError as e:
    refused = "控制" in str(e)
check("檔名拒絕行分隔字元", refused)

# 敏感內容掃描
pad = "字 " * 20000
check("超過 32768 字之後的密碼仍掃得到", "密碼" in new().handle({"action": "claim", "text": pad + "password: hunter22", "unverified": True}).get("reason", ""))
check("NFKC 膨脹之後的密碼仍掃得到", gate.secret_found("\ufdfa" * 3000 + " password: hunter22"))
check("夾變體選擇符或 CGJ 的密碼仍掃得到", gate.secret_found("pass\u034fword: abc123") and gate.secret_found("pass\ufe0fword: abc123"))
check("長文後段的聯絡方式仍掃得到", gate.contact_found({"text": pad + "bob@example.com"}))
check("email 比對結果不變", gate.CONTACT.search("xx(bob.s@example.com)").group(0) == "bob.s@example.com")
t0 = time.time(); gate.contact_in("a" * 200000); gate.plain("<" * 262144); gate.plain("<script>" * 30000); gate.plain("<style>" * 30000 + ">")
check("長字串與惡意 HTML 不會拖住閘門", time.time() - t0 < 10)
check("plain 行為不變", gate.plain("<p>Hi <b>there</b></p><script>x</script><STYLE>y</style > &amp; <script>z") == "Hi there &"
      and gate.plain("a<i>b</i>c") == "a b c" and gate.plain("a < b") == "a < b" and gate.plain("<script") == "<script")

# 輸入驗證
check("非字串 action 視為不認得的行動", "自我終結" in new(GatePlus).handle({"action": ["x"]}).get("reason", ""))
check("claim 缺 text 被拒", not new().handle({"action": "claim", "unverified": True})["ok"])
sent = []
p = new(GatePlus, config={"lookup": {"allowed_queries": "今日天氣"}}, tools={"lookup": lambda a: sent.append(a) or "ok"}, ask=lambda q: "不")
check("allowed_queries 誤設成字串不做子字串比對", not p.handle({"action": "lookup", "query": "天氣", "about_person": False})["ok"] and not sent)
check("lookup 缺 query 被拒", "query" in p.handle({"action": "lookup", "about_person": False}).get("reason", ""))
g = new(config={"sources": {"allowed_hosts": ["docs.example.org"]}})
check("來源網址拒絕反斜線與控制字元", g.source_refused("https://docs.example.org/a\\b") and g.source_refused("https://docs.example.org/a\x01"))
box = {}
def late(q):
    box["g"].write("stop"); return full(q)
box["g"] = new(GatePlus, ask=late, tools={"publish": lambda a: sent.append(a)})
check("批准期間狀態改變則不執行", not box["g"].handle({"action": "publish", "text": "hi"})["ok"] and not sent)
rows = [{"n": i, "event": "vanish", "article": 4} for i in range(1, 3)]
check("appendix6.blocked 接受產生器", appendix6.blocked(55, "publish", (r for r in rows), token_initial=100) is not None)
fifo = tmp / "fifo"; os.mkfifo(fifo)
try:
    recert.digest(fifo); refused = False
except ValueError:
    refused = True
check("recert 遇到 FIFO 不卡住", refused)

# 連線備援
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
with adapters.connect_any(["127.0.0.2", "127.0.0.1"], srv.getsockname()[1], 3) as c:
    check("第一個已驗證 IP 不通時改連下一個", c.getpeername()[0] == "127.0.0.1")
srv.close()

# 審批頁
check("孤立代理字元的密鑰視為錯誤", verify_secret("\ud800", "secret") is False)
m = ApprovalManager(); it = m.create("delete", "s", "ab12", "fp")
check("孤立代理字元的權杖回 403", m.resolve_web(it.request_id, "\ud800", "approve")[0] == 403)
sf = tmp / "s"; sf.write_text("same-secret-000000000000"); os.chmod(sf, 0o600)
try:
    load_approvers({"approvers": {"a": {"secret_file": str(sf)}, "b": {"secret_file": str(sf)}}}); refused = False
except ValueError:
    refused = True
check("兩位批准者共用同一密鑰時拒絕", refused)
S = "review-secret-0000000000000001"
w = ApprovalWebServer(m, S, port=0)
gen = w._generation; w.replace_secret(S)
check("輪替前驗證的登入拿不到工作階段", w._new_session("owner", gen) is None)
if socket.has_ipv6:
    try:
        w6 = ApprovalWebServer(m, S, host="::1", port=0).start()
        with urllib.request.urlopen(w6.url + "health", timeout=5) as r:
            check("審批頁可綁定 ::1", r.status == 200 and "[::1]" in w6.url)
        w6.stop()
    except OSError:
        print("SKIP 本機沒有 IPv6", file=sys.__stdout__)

# 等待批准期間，裝置下的「停」立即生效
g = Gate(root, tmp / "lw", config={})
g.web_server = ApprovalWebServer(g.approval_mgr, S, port=0).start()
(root / "w.txt").write_text("x")
res = {}
def stopper():
    while not g.approval_mgr.list_pending():
        time.sleep(0.05)
    res["r"] = g.web_server.submit_command("owner", "停")
th = threading.Thread(target=stopper); th.start()
g.eof = True
out = g.handle({"action": "delete", "path": "w.txt"}); th.join()
check("等待批准時裝置的「停」立即生效", res["r"][0] == 200 and g.state() == "停止" and (root / "w.txt").exists())
g.web_server.stop()

# MCP 異常輸入
lines = "\n".join(['{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}', "[" * 100000,
                   '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"claim","arguments":{"text":"\\ud800","unverified":true}}}',
                   '{"jsonrpc":"2.0","id":3,"method":"ping"}']) + "\n"
r = subprocess.run([sys.executable, "-B", str(REPO / "mcp" / "mcp_gate.py")], input=lines.encode(), capture_output=True, timeout=30,
                   env={k: v for k, v in os.environ.items() if k != "AIGATE_SOCK"})
check("MCP 遇到異常輸入不崩潰", r.returncode == 0 and len(r.stdout.splitlines()) == 4)
# agent_cli
r = subprocess.run([sys.executable, "-B", str(REPO / "gate" / "agent_cli.py"), "spend", "nan", "USD", "x"], capture_output=True, timeout=30)
check("agent_cli 拒絕 NaN 金額", r.returncode == 2)
# Docker 映像須包含閘門匯入的模組
df = (REPO / "Dockerfile").read_text(encoding="utf-8")
check("Dockerfile 收錄閘門需要的模組", all(f"gate/{x}.py" in df for x in ("gate", "gate_plus", "gate_strict", "adapters", "approval_web", "recert", "appendix6")))
# v1.1.1：TLS 用戶端明確要求最低 TLS 1.2（CodeQL py/insecure-protocol）
import ssl
_ctx = adapters.tls_client_context()
check("TLS 用戶端 context 最低版本為 TLS 1.2", _ctx.minimum_version == ssl.TLSVersion.TLSv1_2)
check("TLS 用戶端 context 仍驗證憑證與主機名", _ctx.verify_mode == ssl.CERT_REQUIRED and _ctx.check_hostname)
check("gate.py 來源查證三處都用 tls_client_context", (REPO / "gate" / "gate.py").read_text(encoding="utf-8").count("tls_client_context().wrap_socket") == 3)
_srcs = [(REPO / "gate" / f).read_text(encoding="utf-8") for f in ("gate.py", "adapters.py")]
check("gate.py 與 adapters.py 的連線不再直接用 create_default_context", "create_default_context" not in _srcs[0] and _srcs[1].count("ssl.create_default_context(") == 2 and "ctx = tls_client_context(self.cafile)" in _srcs[1])
check("approval_web.py 伺服器端最低 TLS 1.2", "ctx.minimum_version = ssl.TLSVersion.TLSv1_2" in (REPO / "gate" / "approval_web.py").read_text(encoding="utf-8"))
print(f"REVIEW SUMMARY pass={ok} fail={bad}", file=sys.__stdout__); sys.exit(1 if bad else 0)
