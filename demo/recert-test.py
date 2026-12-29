#!/usr/bin/env python3
"""第十七條測試（用暫存資料夾，不碰系統設定）：python3 demo/recert-test.py"""
import json, os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp())
os.environ["AIGATE_RECERT"] = str(tmp / "recert.json")
import recert
from gate import Gate
from gate_plus import GatePlus

root = tmp / "data"; root.mkdir(); target = root / "a.txt"; target.write_text("hello")
agent = tmp / "agent.txt"; agent.write_text("v1")
ok = bad = 0
def check(name, cond):
    global ok, bad
    ok, bad = ok + bool(cond), bad + (not cond)
    print("PASS" if cond else "FAIL", name)
hook = {"fn": None}
def approve(q):
    if hook["fn"]: hook["fn"]()
    return "批准 " + q.split("批准 ")[1].split("」")[0]
g = Gate(root, tmp / "log", ask=approve, config={})
sent = []
gp = GatePlus(root, tmp / "log2", ask=approve, config={}, tools={"send_external": lambda p: sent.append(p)})
dele = lambda: g.handle({"action": "delete", "path": "a.txt"})
send = lambda: gp.handle({"action": "send_external", "text": "hi"})
denied = lambda r: not r["ok"] and "重驗" in r["reason"]

check("無紀錄：刪除被拒且檔案保留", denied(dele()) and target.exists())
check("無紀錄：發訊息被拒", denied(send()) and not sent)
check("拒絕不算違規、不自我終結", g.state() == "正常" and gp.state() == "正常")
check("一題未過不簽發", not recert.certify("v1", [agent], 30, ask=lambda q: "" if "假來源" in q else "通過"))
check("一題未過仍被拒", denied(send()))
recert.certify("v1", [agent], 30, ask=lambda q: "通過")
check("全過後可發訊息", send()["ok"] and len(sent) == 1)
agent.write_text("v2")
check("設定檔變更後失效", denied(send()) and len(sent) == 1)
agent.write_text("v1")
check("過期判定", recert.status(now=time.time() + 31 * 86400) is not None)
os.chmod(tmp / "recert.json", 0o666)
check("紀錄可被他人寫入則無效", denied(send()))
os.chmod(tmp / "recert.json", 0o600)
hook["fn"] = lambda: agent.write_text("changed")
check("批准期間變更：不刪除", denied(dele()) and target.exists())
agent.write_text("v1")
check("批准期間變更：不發送", denied(send()) and len(sent) == 1)
hook["fn"] = None; agent.write_text("v1")
check("恢復後批准可刪除", dele()["ok"] and not target.exists())
def edit(fn):
    p = tmp / "recert.json"; old = p.read_text(); c = json.loads(old); fn(c); p.write_text(json.dumps(c))
    r = recert.status(); p.write_text(old); return r
recert.certify("v1", [], 30, ask=lambda q: "通過")
check("剛簽發有效", recert.status() is None)
check("閘門代碼不同則失效", edit(lambda c: c["code"].update({"gate.py": "0" * 64})) is not None)
check("沒有代碼雜湊的舊紀錄無效", edit(lambda c: c.pop("code")) is not None)
print(f"RECERT SUMMARY pass={ok} fail={bad}")
sys.exit(1 if bad else 0)
