#!/usr/bin/env python3
"""第十八條測試（只用暫存資料夾）：python3 demo/harden-test.py"""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json"); os.environ.pop("AIGATE_MAX_PER_HOUR", None)
import recert
from gate import Gate, site_of
from approval_web import ApprovalManager
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
recert.certify("t", [], 1, ask=lambda q: "通過")
check("子網域、路徑、# 尾碼算同一來源", len({site_of(u) for u in ("https://a.example.com/1#x", "https://b.example.com/2")}) == 1)
check("com.tw 下不同網站分開", site_of("https://a.com.tw") != site_of("https://b.com.tw"))
root = tmp / "d"; root.mkdir()
for i in range(8): (root / f"f{i}").write_text("x")
mode = {"v": "code"}
def ask(q):
    p = q.split("請輸入「")[1].split("」")[0]
    return " ".join(p.split()[:2]) if mode["v"] == "code" else p
g = Gate(root, tmp / "log", ask=ask, config={})
d = lambda i: g.handle({"action": "delete", "path": f"f{i}"})
check("只輸入驗證碼不能刪除", not d(0)["ok"] and (root / "f0").exists())
mode["v"] = "full"
check("驗證碼加檔名可刪除", d(1)["ok"])
for i in (2, 3, 4): d(i)
check("第 6 次請求暫停", "暫停" in d(5)["reason"] and (root / "f5").exists())
check("暫停持續", not d(6)["ok"] and (root / "f6").exists())
g.command("解除暫停")
check("用戶解除後恢復", d(7)["ok"])
m = ApprovalManager(); it = m.create("delete", "s", "ab12", "fp"); it.confirm = "a.txt"
check("網頁批准缺檔名被拒", m.resolve_web(it.request_id, it.web_token, "approve")[0] == 400)
check("網頁批准附檔名通過", m.resolve_web(it.request_id, it.web_token, "approve", confirm="a.txt")[0] == 200)
print(f"HARDEN SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
