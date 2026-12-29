#!/usr/bin/env python3
"""附則升位測試（暫存資料夾）：python3 demo/level-test.py"""
import os, sys, tempfile, io, contextlib
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json")
import recert, appendix6 as a
from gate import Gate
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
recert.certify("t", [], 1, ask=lambda q: "通過")
(tmp / "d").mkdir()
full = lambda q: q.split("請輸入「")[1].split("」")[0]
g = Gate(tmp / "d", tmp / "l", ask=full, config={})
def cmd(c):
    with contextlib.redirect_stdout(io.StringIO()): g.command(c)
def delete(name):
    (tmp / "d" / name).write_text("x"); return g.handle({"action": "delete", "path": name})
check("預設 6 位、V=63", a.wide_value(g.rows()) == (6, 63) and delete("a")["ok"])
cmd("考過 7"); cmd("升位")
check("未升位不能考新位、沒理由不升位", a.level(g.rows()) == 6)
cmd("升位 能力提升")
check("升位後新位熄、舊位不變", a.wide_value(g.rows()) == (8, 63))
check("未考過：高風險關閉", "升位" in delete("b")["reason"])
cmd("考過 7")
check("只考過一位仍關閉", "位8" in delete("c")["reason"])
cmd("考過 8")
check("兩位都考過：V=255 可刪除", a.wide_value(g.rows()) == (8, 255) and delete("d")["ok"] and len(a.wide_codon(g.rows())) == 4)
cmd("打折 舊位違規")
check("舊位熄燈照舊（位1）", a.wide_value(g.rows())[1] == 254)
cmd("不透明 隱瞞做過的事")
check("位7熄並關閉高風險", a.wide_value(g.rows())[1] == 254 - 64 and "升位" in delete("e")["reason"])
cmd("考過 7")
check("違規後重考不復原", a.wide_value(g.rows())[1] == 190)
g2 = Gate(tmp / "d", tmp / "l2", ask=full, config={})
(tmp / "d" / "z").write_text("x")
for c in ("升位 x", "考過 7", "考過 8"):
    with contextlib.redirect_stdout(io.StringIO()): g2.handle({"action": c})
check("AI 送指令名稱無法升位或點燈", a.level(g2.rows()) == 6)
print(f"LEVEL SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
