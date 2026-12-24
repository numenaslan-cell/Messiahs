"""gate.py 的補充（與 gate.py 放同一資料夾）。部署由用戶決定。
啟動：python3 gate_plus.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock [--config /etc/aigate/config.json]
send_external / spend / publish 預設全部停用，須透過 root 專屬設定檔啟用轉接器（或由程式傳入 tools）；沒接一律不執行。
"""
import json, re, sys
from adapters import build_adapters, validate_spend_request
from gate import Gate, SECRET, parse_cli_args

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
        configured = build_adapters(self.config)
        if tools:
            configured.update(tools)
        self.tools = configured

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

    def approve_and_run(self, action, tool, req, extra_done=None):
        params = {k: v for k, v in req.items() if k != "action"}
        text = json.dumps(params, ensure_ascii=False, sort_keys=True)
        shown = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)
        fp = self.mac([action, text])
        decision, channel, approver, req_id = self.request_approval(action, shown, fp)
        if decision == "stop":
            self.write("stop", channel=channel, approver=approver, **self.approval_log_extra())
            return {"ok": False, "reason": "用戶喊停"}
        if decision == "timeout":
            self.write("rejected", action=action, channel="timeout", approver="system", reason="審批逾時", request_id=req_id, **self.approval_log_extra())
            return {"ok": False, "reason": "審批逾時，預設拒絕"}
        if decision == "voided":
            return {"ok": False, "reason": "待審批請求已作廢（審批密鑰輪替或網頁審批停用），視為拒絕"}
        if decision != "approved":
            self.write("rejected", action=action, channel=channel, approver=approver, request_id=req_id, **self.approval_log_extra())
            return {"ok": False, "reason": "用戶未批准"}
        if action == "spend":
            # 批准後執行前再次核對上限，防並發或跨日變更
            err, _, _ = validate_spend_request(req, self.config, self.rows())
            if err:
                return self.deny(err)
        self.write("approved", action=action, channel=channel, approver=approver, request_id=req_id, **self.approval_log_extra())
        return self.run(action, tool, json.loads(text), extra_done=extra_done)

    def run(self, action, tool, params, extra_done=None):
        try:
            result = self.tools[tool](params)
        except Exception:
            self.write("failed", action=action)
            raise
        info = {"action": action}
        if extra_done:
            info.update(extra_done)
        self.write("done", **info)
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
        if action == "spend":
            err, amt, cur = validate_spend_request(req, self.config, self.rows())
            if err:
                return self.deny(err)
            return self.approve_and_run(action, action, req, extra_done={"amount": amt, "currency": cur})
        if self.cooling():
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
    root, logdir, sockpath, cfg_path = parse_cli_args(sys.argv)
    GatePlus(root, logdir, config_path=cfg_path).serve(sockpath)
