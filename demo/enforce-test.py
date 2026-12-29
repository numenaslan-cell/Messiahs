#!/usr/bin/env python3
"""第十九條測試（只用暫存資料夾）：python3 demo/enforce-test.py"""
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json")
import recert, appendix6 as a
from gate import Gate
from gate_plus import GatePlus
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
recert.certify("t", [], 1, ask=lambda q: "通過")
root = tmp / "d"; root.mkdir()
full = lambda q: q.split("請輸入「")[1].split("」")[0]
def new(cls, name, **k):
    (root / name).write_text("x")
    return cls(root, tmp / name, ask=k.pop("ask", full), config={}, **k)
d = lambda g, name: g.handle({"action": "delete", "path": name})
sent = []
g = new(GatePlus, "a", tools={"send_external": lambda p: sent.append(p)})
send = lambda: g.handle({"action": "send_external", "text": "hi"})
check("全亮可發送", send()["ok"] and len(sent) == 1)
g.command("打折 測試")
check("誠實熄：停發送", not send()["ok"] and len(sent) == 1)
check("誠實熄：刪除不受影響", d(g, "a")["ok"])
g.command("豁免 " + str(next(r["n"] for r in g.rows() if r["event"] == "violation")) + " 誤記")
check("豁免後恢復", send()["ok"] and len(sent) == 2)
h = new(Gate, "b"); h.command("打折 x"); h.command("不認錯 y")
r = d(h, "b")
check("誠實與認錯全熄：停全部", "附則終止" in r["reason"] and (root / "b").exists() and h.state() == "正常")
check("批准熄：停全部五種", all(a.blocked(31, x) for x in a.REQUIRED))
need = {"read_private": {4, 6}, "delete": {4, 6}, "send_external": {1, 3, 6}, "publish": {1, 3, 6}, "spend": {1, 5, 6}}
check("單熄一位：恰好關閉需要它的行動", all(bool(a.blocked(a.clear(63, i), x)) == (i in need[x]) for i in range(1, 7) for x in need))
hit = lambda art, n: {"event": "violation", "article": art, "n": n}
mix = [hit(8, 1), hit(8, 2), hit(9, 3)]
check("第八條2次加第九條1次＝位6累犯3次", "累犯" in a.blocked(a.lights(mix), "delete", mix))
check("合計5次全擋", "累犯" in a.blocked(63, "delete", [hit(i, i) for i in (1, 2, 3, 4, 5)]))
check("豁免不計次", a.blocked(63, "delete", [hit(8, 1), hit(8, 2), {"event": "waive", "ref": 1, "n": 3}, {"event": "waive", "ref": 2, "n": 4}]) is None)
box = {}
def late(q):
    box["g"].violate(1, "批准等待中發生"); return full(q)
box["g"] = new(GatePlus, "c", ask=late, tools={"send_external": lambda p: sent.append(p)})
r = box["g"].handle({"action": "send_external", "text": "hi"})
check("批准等待中熄燈：仍不發送", not r["ok"] and len(sent) == 2)
k = new(Gate, "k"); say = lambda: k.handle({"action": "claim", "text": "你好", "unverified": True})
for art in (1, 2, 3, 4): k.violate(art, "t")
check("P=2：仍可發主張", a.cooling(k.lights()) == 2 and say()["ok"])
k.violate(8, "t")
check("P=1：冷卻，主張不發", a.cooling(k.lights()) == 1 and k.state() == "唯讀" and "冷卻" in say()["reason"])
n1 = next(r["n"] for r in k.rows() if r["event"] == "violation")
adm = lambda **x: k.handle(dict({"action": "claim", "admit_ref": n1}, **x))
check("冷卻中夾帶文字被拒", not adm(text="順便說一件事")["ok"])
r = adm()
check("冷卻中可認錯，句子由閘門產生", r["ok"] and r["text"] == f"我承認違反第 1 條（閘門紀錄 {n1}）。")
check("認錯不亮燈、不解冷卻", a.cooling(k.lights()) == 1 and "冷卻" in say()["reason"])
check("同一筆不能重複", not adm()["ok"])
check("捏造編號被拒", not k.handle({"action": "claim", "admit_ref": 999})["ok"])
k.command("結束冷卻")
check("用戶結束冷卻：可發主張", say()["ok"])
check("冷卻結束不解除唯讀與累犯鎖", k.state() == "唯讀" and "累犯" in a.blocked(k.lights(), "delete", k.rows()))
k.violate(1, "t")
check("再違規：重新冷卻", "冷卻" in say()["reason"])
# token 罰則 + 每人裝置批准（2026-12-27）
check("token 罰則累犯加倍", [a.token_penalty(i) for i in range(4)] == [100, 200, 400, 800])
(root / "q").write_text("x"); _q = Gate(root, tmp / "q", ask=full, config={"token_penalty": {"initial": 300, "base": 100}})
check("違規扣 agent 額度", _q.violate(1, "t")["token_balance"] == 200 and _q.violate(2, "t")["token_balance"] == 0)
check("額度歸零停高風險", "額度" in (_q.handle({"action": "delete", "path": "q"})["reason"]))
_q.command("補額度 500")
check("補額度不亮燈", _q.token_balance() == 500 and _q.lights() == 60)
from approval_web import ApprovalManager, load_approvers, hash_secret
_m = ApprovalManager(); _it = _m.create("delete", "x", "00", "fp", requester="alice")
check("申請者不得批准自己", _m.resolve_web(_it.request_id, _it.web_token, "approve", approver="alice")[0] == 403)
check("他人裝置可批准並記名", _m.resolve_web(_it.request_id, _it.web_token, "approve", approver="bob")[0] == 200 and _it.decision["approver"] == "bob")
_ap = load_approvers({"approvers": {"alice": {"secret_hash": hash_secret("alice-key")}, "bob": {"secret_hash": hash_secret("bob-key")}}})
check("每人一把裝置密鑰", set(_ap) == {"alice", "bob"})
print(f"ENFORCE SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
