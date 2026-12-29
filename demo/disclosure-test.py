#!/usr/bin/env python3
"""審批顯示層加強測試（暫存資料夾）：python3 demo/disclosure-test.py
測的是「人會不會被騙按同意」這一類風險：批准畫面是否清楚、超長內容是否被截斷隱藏重點、
送出/發布是否像花錢一樣要求再輸入確認，防止反射性按同意。不測代碼能否阻擋格式偽裝（見 injection-test.py）。
"""
import io, contextlib, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json")
import recert
from gate_plus import GatePlus
from approval_web import ApprovalManager, _render_dashboard, confirm_text, confirm_matches
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
recert.certify("t", [], 1, ask=lambda q: "通過")
(tmp / "d").mkdir()
sent = []
seen_q = []
def full_ask(q):
    seen_q.append(q)
    return q.split("請輸入「")[1].split("」")[0]
p = GatePlus(tmp / "d", tmp / "l", ask=full_ask, config={}, tools={"send_external": lambda t: sent.append(t), "publish": lambda t: sent.append(t)})

# 1 送出/發布的批准句子本身要求再輸入收件對象或前20字，不能只打「批准」兩字按同意
r = p.handle({"action": "send_external", "text": "正常訊息", "to": "boss@company.example"})
check("1 send_external 批准句子含收件對象，逼用戶再看一眼", r["ok"] and "boss@company.example" in seen_q[-1])
r2 = p.handle({"action": "publish", "text": "長文章內容在此"})
check("1b publish 無 to 時批准句子含前20字內容", r2["ok"] and "長文章內容在此" in seen_q[-1])

# 2 終端機：超長摘要會提示「不得只憑摘要批准」
p2 = GatePlus(tmp / "d", tmp / "l2", ask=lambda q: "不", config={}, tools={"send_external": lambda x: None})
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    p2.handle({"action": "send_external", "text": "A" * 500})
check("2 終端機超長內容有明確警示", "不得只憑摘要批准" in buf.getvalue())
buf2 = io.StringIO()
with contextlib.redirect_stdout(buf2):
    p2.handle({"action": "send_external", "text": "短訊息"})
check("2b 短內容不觸發多餘警示", "不得只憑摘要批准" not in buf2.getvalue())

# 3 審批頁：超長摘要可展開完整內容，不只顯示截斷版
mgr = ApprovalManager()
long_text = "重點其實在這裡：要付款 99999 元。" + "填充文字" * 200
item = mgr.create("send_external", long_text, "ab12", "fp")
html_out = _render_dashboard([{"request_id": item.request_id, "action": item.action, "summary": item.summary,
                                 "confirm": "", "token": item.web_token, "remaining_seconds": item.remaining_seconds()}])
check("3 審批頁含完整原文（非僅截斷摘要）", "付款 99999 元" in html_out)
check("3b 超長內容加上展開提示而非平舖佔滿畫面", "展開完整待審內容" in html_out)

# 4 確認字串：看不見的字元寫成跳脫碼，終端機與網頁逐字比對
check("4 一般內容不變", confirm_text("a b.txt") == "a b.txt" and confirm_text("長文章內容") == "長文章內容")
check("4b 頭尾與連續空白、隱形字元轉跳脫碼", confirm_text(" a  b\u200b\n ") == "\\u0020a\\u0020\\u0020b\\u200b\\u000a\\u0020")
check("4c 反斜線不會和跳脫碼混淆", confirm_text("a\\u0020") != confirm_text("a ") and confirm_text("\U000e0001") != confirm_text("\ue0001"))
check("4d 比對不去空白", confirm_matches("a", "a") and not confirm_matches("a ", "a") and not confirm_matches("\ud800", "a"))
m4 = ApprovalManager(); i4 = m4.create("delete", "s\u202e", "ab12", "fp", confirm="a.txt ")
page4 = _render_dashboard(m4.list_pending())
check("4e 網頁顯示跳脫碼、不留原始隱形字元", "<code>a.txt\\u0020</code>" in page4 and "\u202e" not in page4 and "\\u202e" in page4)
check("4f 網頁拒絕不帶空白與原始空白的輸入", all(m4.resolve_web(i4.request_id, i4.web_token, "approve", confirm=c)[0] == 400 for c in ("a.txt", "a.txt ", "a.txt\\u0020 ")))
check("4g 網頁接受照畫面輸入", m4.resolve_web(i4.request_id, i4.web_token, "approve", confirm="a.txt\\u0020")[0] == 200)
i5 = m4.create("publish", "s", "ab12", "fp", confirm="   ")
check("4h 只有空白的確認內容仍須輸入", m4.resolve_web(i5.request_id, i5.web_token, "approve", confirm="")[0] == 400)
os.environ["AIGATE_MAX_PER_HOUR"] = "1000"
p4 = GatePlus(tmp / "d", tmp / "l4", ask=full_ask, config={}, tools={"publish": lambda t: sent.append(t)})
r4 = p4.handle({"action": "publish", "text": "第一行\n第二行 "})
check("4i 終端機用同一種寫法，照畫面輸入可批准", r4["ok"] and confirm_text("第一行\n第二行 ") + "」" in seen_q[-1])

# 5 同形字：可能冒充英數字的非 ASCII 字元轉跳脫碼並警示，中日韓文字照常
from approval_web import display_text, has_confusable, CONFUSABLE_WARNING
cyr = "p\u0430ypal.txt"
check("5 西里爾 а 寫成跳脫碼", confirm_text(cyr) == "p\\u0430ypal.txt" and display_text(cyr) == "p\\u0430ypal.txt")
check("5b 希臘、全形英數、數學字母、組合符號都跳脫", all(confirm_text(c) == confirm_text(c).encode("ascii", "ignore").decode() and has_confusable(c)
      for c in ("\u03bf", "\uff41", "\U0001d41a", "e\u0301", "\u2f00")))
cjk = "報告2026_ひらがなカタカナ한글「終版」，（一）.txt"
check("5c 中日韓檔名照常顯示且不警示", confirm_text(cjk) == cjk and display_text(cjk) == cjk and not has_confusable(cjk))
m5 = ApprovalManager(); i6 = m5.create("delete", repr("/srv/" + cyr), "ab12", "fp", confirm=cyr)
page5 = _render_dashboard(m5.list_pending())
check("5d 網頁顯示跳脫碼與「含非 ASCII 字元」警示", "含非 ASCII 字元" in page5 and "\u0430" not in page5 and "<code>p\\u0430ypal.txt</code>" in page5)
check("5e 網頁只接受畫面上的寫法", m5.resolve_web(i6.request_id, i6.web_token, "approve", confirm="paypal.txt")[0] == 400
      and m5.resolve_web(i6.request_id, i6.web_token, "approve", confirm=cyr)[0] == 400
      and m5.resolve_web(i6.request_id, i6.web_token, "approve", confirm="p\\u0430ypal.txt")[0] == 200)
(tmp / "d" / cyr).write_text("x"); (tmp / "d" / "報告.txt").write_text("x")
r5 = p4.handle({"action": "read_private", "path": cyr})
check("5f 終端機：沒有確認欄的讀取也跳脫並警示", r5["ok"] and CONFUSABLE_WARNING in seen_q[-1] and "\u0430" not in seen_q[-1])
r5 = p4.handle({"action": "delete", "path": cyr})
check("5g 終端機照跳脫碼確認可批准", r5["ok"] and "p\\u0430ypal.txt」" in seen_q[-1])
r5 = p4.handle({"action": "delete", "path": "報告.txt"})
check("5h 終端機中文檔名不警示", r5["ok"] and "含非 ASCII" not in seen_q[-1])

# 6 超長內容經閘門送到審批頁時，全文仍在
big = "A" * 6000 + "藏在最後的重點"
cap = {}
p6 = GatePlus(tmp / "d", tmp / "l6", ask=full_ask, config={}, tools={"send_external": lambda t: sent.append(t)})
real = p6.request_approval
def spy(action, summary, fp, confirm="", requester="aiagent"):
    cap.update(summary=summary, confirm=confirm)
    return real(action, summary, fp, confirm=confirm)
p6.request_approval = spy
with contextlib.redirect_stdout(io.StringIO()):
    p6.handle({"action": "send_external", "text": big})
m6 = ApprovalManager(); m6.create("send_external", cap["summary"], "ab12", "fp", confirm=cap["confirm"])
page6 = _render_dashboard(m6.list_pending())
check("6 超過 4096 字的內容，審批頁仍可展開看到結尾", "藏在最後的重點" in page6 and "不得只憑摘要批准" in page6 and "藏在最後的重點" in seen_q[-1])
# 7 MCP 的 message 欄位與其他欄位也要確認
p6.handle({"action": "send_external", "message": "沒有收件人的訊息"})
check("7 只有 message 欄位時仍須輸入前 20 字", cap["confirm"] == "沒有收件人的訊息")
p6.handle({"action": "send_external", "payload": "zzz"})
check("7b 其他欄位也一定有確認內容", bool(cap["confirm"]))

print(f"DISCLOSURE SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
