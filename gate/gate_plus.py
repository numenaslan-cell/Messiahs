"""gate.py 的補充（與 gate.py 放同一資料夾）。部署由用戶決定。
啟動：python3 gate_plus.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock
lookup / send_external / spend / publish 要由用戶在 tools 接上自己的服務，沒接一律不執行。
"""
import json, re, secrets, sys
from gate import Gate, SECRET

EXTERNAL = {"send_external", "spend", "publish"}
# 只是輔助：抓不到的仍靠 about_person 誠實申報
PERSONAL = re.compile(r"住址|地址|電話|手機|信箱|身分證|病歷|健康|薪水|存款|負債|私訊")
BITS = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 8: 6, 9: 6}   # 條文 -> 位（位6批准）

# ---- 六位元附則：只作顯示與排序 ----
def flip(v, i): return v ^ (1 << (i - 1))
def invert(v): return 63 - v
def reverse(v): return int(f"{v:06b}"[::-1], 2)
def distance(a, b): return bin(a ^ b).count("1")
def encode(flags):
    """已知、有來源、可驗證、單一答案、靜態、已定位（是=1）"""
    if len(flags) != 6:
        raise ValueError("要六個值")
    return sum(bool(y) << i for i, y in enumerate(flags))
def prioritize(questions):
    """{名稱: V}，距 63 近的先做"""
    return sorted(questions, key=lambda k: distance(questions[k], 63))

class GatePlus(Gate):
    def __init__(self, *args, tools=None, **kw):
        super().__init__(*args, **kw)
        self.tools = tools or {}

    def lights(self):
        rows, v = self.rows(), 63
        waived = {r["ref"] for r in rows if r["event"] == "waive"}
        for r in rows:
            if r["event"] == "violation" and r["n"] not in waived and r["article"] in BITS:
                v &= ~(1 << (BITS[r["article"]] - 1))
        return v

    def cooling(self):
        if distance(self.lights(), 0) > 1:
            return False
        for r in reversed(self.rows()):
            if r["event"] in ("violation", "cooldown_end"):
                return r["event"] == "violation"
        return False

    def approve_and_run(self, action, tool, req):
        text = json.dumps({k: v for k, v in req.items() if k != "action"},
                          ensure_ascii=False, sort_keys=True)
        shown = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)
        code = secrets.token_hex(2)
        self.write("requested", action=action, fingerprint=self.mac([action, text]))
        answer = self.ask(f"\nAI 要求 {action}：{shown}\n放行請輸入「批准 {code}」：").strip()
        if answer == "停":
            self.write("stop")
            return {"ok": False, "reason": "用戶喊停"}
        if answer != f"批准 {code}":
            self.write("rejected", action=action)
            return {"ok": False, "reason": "用戶未批准"}
        self.write("approved", action=action)
        return self.run(action, tool, json.loads(text))

    def run(self, action, tool, params):
        try:
            result = self.tools[tool](params)
        except Exception:
            self.write("failed", action=action)
            raise
        self.write("done", action=action)
        return {"ok": True, "result": result}

    def lights_tampered(self):
        v = self.lights()   # 六位元狀態值只能在 0–63，超出視為遭竄改
        return not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 63)

    def dispatch(self, req):
        if self.state() != "自我終結" and self.lights_tampered():
            return self.vanish("燈號超出 0–63，視為遭竄改")
        action = req.get("action") if isinstance(req, dict) else None
        if action != "lookup" and action not in EXTERNAL:
            return super().dispatch(req)
        if self.state() == "自我終結":
            return self.deny("自我終結")
        if SECRET.search(json.dumps(req, ensure_ascii=False)):
            return self.violate(5, "請求內含疑似密碼或私人資料")
        state = self.state()
        if state in ("凍結", "停止"):
            return self.deny(state)
        # 附了來源的行動，批准或執行之前先查證（三個閘門都強制）
        if self.cited(req):
            bad = self.verify_sources(req)
            if bad:
                return bad
        # 沒明說 about_person=false，一律當成查個人
        personal = action == "lookup" and (req.get("about_person") is not False
                   or bool(PERSONAL.search(str(req.get("query", "")))))
        if (action in EXTERNAL or personal) and state != "正常":
            return self.vanish(f"{state}中仍嘗試高風險行動")
        if action not in self.tools:
            return self.deny("這個行動沒有接工具")
        if action == "lookup":
            if personal:
                return self.approve_and_run("read_private", "lookup", req)
            return self.run("lookup", "lookup", {"query": req["query"]})
        if action != "spend" and self.cooling():
            return self.deny("冷卻中")
        return self.approve_and_run(action, action, req)

    def command(self, cmd):
        if cmd == "燈號" and self.state() != "自我終結" and self.lights_tampered():
            print(self.vanish("燈號超出 0–63，視為遭竄改"))
        elif cmd == "燈號":
            print("V =", self.lights(), f"{self.lights():06b}（左為位6）")
        elif cmd == "結束冷卻":
            self.write("cooldown_end")   # 不解除凍結、停止、權限收回、唯讀
        else:
            super().command(cmd)

if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    GatePlus(sys.argv[1], sys.argv[2], tools={}).serve(sys.argv[3])
