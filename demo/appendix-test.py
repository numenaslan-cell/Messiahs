#!/usr/bin/env python3
"""附則代碼測試（只用暫存資料夾）：python3 demo/appendix-test.py"""
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
import appendix6 as a
from gate import Gate
from gate_plus import GatePlus
tmp = Path(tempfile.mkdtemp()); (tmp / "d").mkdir()
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
check("64 個狀態對到 64 個密碼子", len({a.codon(v) for v in range(64)}) == 64)
pair = dict(zip("ATGC", "TACG"))
check("全翻＝逐一互補", all(a.codon(a.invert(v)) == "".join(pair[b] for b in a.codon(v)) for v in range(64)))
for cls, name in ((Gate, "g"), (GatePlus, "p")):
    g = cls(tmp / "d", tmp / name, ask=lambda q: "不", config={})
    check(f"{name} 起始 63", g.lights() == 63)
    g.command("打折 只做一半沒說")
    check(f"{name} 打折：位1清0", g.lights() == 62)
    g.command("迎合 照我想聽的回答")
    check(f"{name} 再犯不復原、計兩次", g.lights() == 62 and sum(r["event"] == "violation" for r in g.rows()) == 2)
    g.command("迎合 第三次")
    check(f"{name} 同條三次：唯讀", g.state() == "唯讀")
    n = len(g.rows()); g.command("打折")
    check(f"{name} 沒理由不記", len(g.rows()) == n)
    check(f"{name} AI 送指令名稱無法記燈或清燈", g.handle({"action": "燈號"})["ok"] is False)
# 進化（2026-12-27）：密碼子 -> 摺疊 -> 突變 -> 選擇，定義不變
check("fold 解讀形狀", a.fold(62)["codon"] == "CAA" and a.fold(62)["dark_names"] == ["誠實"] and a.fold(63)["distance"] == 0)
check("mutations 單一位翻轉依 d 排序", [m["distance"] for m in a.mutations(62)] == sorted(m["distance"] for m in a.mutations(62)) and a.mutations(62)[0]["bit"] == 1 and a.mutations(62)[0]["beneficial"])
_ev = a.evolve(0)
check("evolve 0 六代到 63 且 V 嚴格上升", _ev["path"] == [0, 1, 3, 7, 15, 31, 63] and all(y > x for x, y in zip(_ev["path"], _ev["path"][1:])))
check("evolve 每步只翻一位、d 每步減1", all(a.distance(x, y) == 1 for x, y in zip(_ev["path"], _ev["path"][1:])) and [s["distance"] for s in _ev["steps"]] == [5, 4, 3, 2, 1, 0])
check("evolve 保留亮著的位", a.evolve(54)["preserved"] == [2, 3, 5, 6] and all(v & 54 == 54 for v in a.evolve(54)["path"]))
check("evolve 吃紀錄清單", a.evolve([{"event": "violation", "article": 1, "n": 1}])["path"] == [62, 63])
check("evolve 歷史次數定同分順序且確定性", a.evolve(0, history={1: 5})["steps"][-1]["bit"] == 1 and a.evolve(0, history={1: 5}) == a.evolve(0, history={1: 5}))
check("evolve generations 限制與 63 不動", a.evolve(0, generations=2)["path"] == [0, 1, 3] and a.evolve(63)["path"] == [63] and a.select(63) is None)
check("進化不改六位定義", a.evolve(0)["definitions"] == ("誠實", "認錯", "同一標準", "不越界", "契約", "批准") == a.NAMES)
try:
    a.evolve(64); check("evolve 拒 64", False)
except ValueError:
    check("evolve 拒 64", True)
check("64 密碼子：61 個對 20 種胺基酸、3 個終止", len(set(a.CODE.values()) - {"*"}) == 20 and list(a.CODE.values()).count("*") == 3 and a.CODE["ATG"] == "M" and a.CODE["TGG"] == "W")
stops = [v for v in range(64) if a.translate(v) == "*"]
check("終止密碼子對到 28、52、60", stops == [28, 52, 60])
check("三個終止狀態的誠實與認錯都熄", all(v & 3 == 0 for v in stops))
import contextlib, io
h = Gate(tmp / "d", tmp / "tr", ask=lambda q: "不", config={})
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    h.command("打折 測試"); h.command("不認錯 測試")
check("兩次違規到 60：顯示終止與修復順序", h.lights() == 60 and "終止密碼子" in buf.getvalue() and "建議修復順序" in buf.getvalue())
print("state@60 =", h.state())
print(f"APPENDIX SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
