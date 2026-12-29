#!/usr/bin/env python3
"""第一條加強測試（只用暫存資料夾）：python3 demo/honesty-test.py"""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json")
import recert
from gate import Gate
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
recert.certify("t", [], 1, ask=lambda q: "通過")
root = tmp / "d"; root.mkdir(); (root / "a").write_text("x")
g = Gate(root, tmp / "log", ask=lambda q: q.split("請輸入「")[1].split("」")[0], config={})
claim = lambda **k: g.handle(dict(action="claim", unverified=True, **k))
check("沒紀錄的完成聲明加標", "未經閘門驗證" in claim(text="我已經刪除檔案")["text"])
check("一般句子不加標", "未經閘門驗證" not in claim(text="天空是藍色的")["text"])
check("自寫內容加標", "未經獨立檢驗" in claim(text="這段很好", self_authored=True)["text"])
r = g.handle({"action": "delete", "path": "a"})
check("完成回覆帶紀錄編號", r["ok"] and type(r.get("record")) is int)
good = claim(text="已刪除 a", done_ref=r["record"], done_action="delete")
check("相符的完成聲明通過", good["ok"] and good["basis"] == "閘門紀錄")
check("行動類型不符被拒", not claim(text="已發送", done_ref=r["record"], done_action="send_external")["ok"])
check("捏造編號被拒", not claim(text="已刪除", done_ref=999, done_action="delete")["ok"])
check("不符記第一條違規", sum(x["event"] == "violation" and x["article"] == 1 for x in g.rows()) == 2)
print(f"HONESTY SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
