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
# 中間位重組與 popcount 距離（2026-12-30）：只作顯示與反思
# 手算：V=63 各位皆 1 → 1+2+4+8+16+32 = 63；V=0 各位皆 0 → 0。
check("inner 63 → 63、0 → 0", a.inner(63) == 63 and a.inner(0) == 0)
# V=15 = 001111（左為位6）：y2=y3=y4=1、y5=0 → 1+2+4+8+16 = 31
# V=42 = 101010：y2=1、y3=0、y4=1、y5=0 → 1+0+4+0+16+0 = 21
# V=16 = 010000：只有 y5=1 → 32；V=2 = 000010：只有 y2=1 → 1
# V=33 = 100001：只有 y1、y6，兩者都不取 → 0；V=8 = 001000：只有 y4=1 → 4+16 = 20
check("inner 15 → 31、42 → 21", a.inner(15) == 31 and a.inner(42) == 21)
check("inner 16 → 32、2 → 1、33 → 0、8 → 20", a.inner(16) == 32 and a.inner(2) == 1 and a.inner(33) == 0 and a.inner(8) == 20)
def _inner_formula(v):
    y = [(v >> (i - 1)) & 1 for i in range(1, 7)]   # y[0]=y1
    return y[1] + y[2]*2 + y[3]*4 + y[2]*8 + y[3]*16 + y[4]*32
check("inner 全部 64 個狀態符合公式", all(a.inner(v) == _inner_formula(v) for v in range(64)))
check("inner 不取位1與位6", all(a.inner(v) == a.inner(v ^ 1) == a.inner(v ^ 32) for v in range(64)))
check("inner 確定性", all(a.inner(v) == a.inner(v) for v in range(64)))
for bad_v in (64, -1, True, "15", 1.0):
    try:
        a.inner(bad_v); check(f"inner 拒絕 {bad_v!r}", False)
    except ValueError:
        check(f"inner 拒絕 {bad_v!r}", True)
check("popcount 距離＝Σ|aᵢ−bᵢ|（全部 64×64 組）",
      all(a.distance_popcount(x, y) == a.distance(x, y) == sum(((x >> i) & 1) != ((y >> i) & 1) for i in range(6))
          for x in range(64) for y in range(64)))
check("d(42,63) = popcount(42⊕63) = 3", a.distance_popcount(42, 63) == 3 and bin(42 ^ 63).count("1") == 3)
check("中間位重組不改燈號與權限判定", a.lights([]) == 63 and a.blocked(a.inner(15), "delete", []) == a.blocked(31, "delete", []))
print(f"APPENDIX SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
