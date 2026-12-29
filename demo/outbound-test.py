#!/usr/bin/env python3
"""第二十條測試（暫存資料夾、假工具）：python3 demo/outbound-test.py"""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json"); os.environ.pop("AIGATE_SOURCE_HOSTS", None)
import recert, adapters
from gate import Gate
from gate_plus import GatePlus
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
(tmp / "d").mkdir(); (tmp / "d" / "x").write_text("x")
Q = "這是一段用來通過查證的公開網頁引文"
seen, sent = [], []
def fetch(u, *a, **k): seen.append(u); return Q + "內容"
cfg = {"sources": {"allowed_hosts": ["docs.example.org"]}, "lookup": {"allowed_queries": ["今日天氣"]}}
claim = lambda g, u: g.handle({"action": "claim", "text": "t", "sources": [u], "quote": Q})
g = Gate(tmp / "d", tmp / "a", ask=lambda q: "不", config=cfg, fetcher=fetch)
urls = ["https://evil.example/c", "https://docs.example.org/p?d=secret", "https://docs.example.org/p#d",
        "https://data.docs.example.org/p", "https://u@docs.example.org/p", "https://docs.example.org:8443/p", "https://docs.example.org/" + "a" * 200]
check("白名單外與夾帶網址一律不連", all(not claim(g, u)["ok"] for u in urls) and not seen)
check("白名單內可查證", claim(g, "https://docs.example.org/p")["ok"] and len(seen) == 1)
empty = Gate(tmp / "d", tmp / "e", ask=lambda q: "不", config={}, fetcher=fetch)
check("未設白名單＝全部不連", not claim(empty, "https://docs.example.org/p")["ok"] and len(seen) == 1)
recert.certify("t", [], 1, ask=lambda q: "通過")
p = GatePlus(tmp / "d", tmp / "p", ask=lambda q: "不", config=cfg, tools={"lookup": lambda a: sent.append(a) or "ok"})
look = lambda q: p.handle({"action": "lookup", "query": q, "about_person": False})
check("一般查詢未批准不送出", not look("PROJECT PLAN")["ok"] and not sent)
check("逐字白名單查詢可送", look("今日天氣")["ok"] and len(sent) == 1)
for _ in range(3): g.violate(8, "t")
n = len(seen)
g.handle({"action": "delete", "path": "x", "sources": ["https://docs.example.org/p"], "quote": Q})
check("唯讀中的行動不連網", len(seen) == n)
v = Gate(tmp / "d", tmp / "v", ask=lambda q: "不", config={})
before = v.token_balance(); v.handle({"action": "nonsense"})
check("越權扣額度並熄位4", v.token_balance() == before - 100 and v.lights() == 63 - 8)
v.command("豁免 1 誤記")
check("越權不得豁免", v.lights() == 63 - 8 and v.token_balance() == before - 100)
def boom(a): raise TimeoutError
sp = {"adapters": {"spend": {"allowed_currencies": ["USD"], "per_action_cap": 10, "daily_cap": 10}}}
full = lambda q: q.split("請輸入「")[1].split("」")[0]
s = GatePlus(tmp / "d", tmp / "s", ask=full, config=sp, tools={"spend": boom})
pay = {"action": "spend", "amount": 8, "currency": "USD"}
s.handle(pay)
check("逾時的花費仍計入上限", "每日上限" in s.handle(pay).get("reason", ""))
ref = next(r["n"] for r in s.rows() if r["event"] == "spend_reserved"); s.command(f"退回花費 {ref}")
check("用戶退回後恢復額度", adapters.validate_spend_request(pay, sp, s.rows())[0] is None)
print(f"OUTBOUND SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
