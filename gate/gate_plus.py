"""gate.py 的補充（與 gate.py 放同一資料夾）。部署由用戶決定。
啟動：python3 gate_plus.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock [--config /etc/aigate/config.json]
send_external / spend / publish 預設全部停用，須透過 root 專屬設定檔啟用轉接器（或由程式傳入 tools）；沒接一律不執行。
"""
import json, re, sys
from adapters import build_adapters, validate_spend_request
import recert
import appendix6
from gate import Gate, clean_text, contact_found, parse_cli_args, secret_found

EXTERNAL = {"send_external", "spend", "publish"}
# 只是輔助：抓不到的仍靠 about_person 誠實申報
PERSONAL = re.compile(r"住址|地址|電話|手機|信箱|身分證|病歷|健康|薪水|存款|負債|私訊")
_TO_KEYS = ("to", "recipient", "recipients", "destination")
_BODY_KEYS = ("text", "message", "body", "content", "summary", "title", "subject", "post")


def _as_text(v):
    if v is None or v == "" or v == [] or v == {}:
        return ""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True)


def confirm_for(req, text):
    """送出/發布的確認內容：收件對象，否則內容前 20 字（MCP 用 message 欄位）。
    都沒有時取整份參數的前 20 字，確保一定要再輸入。"""
    for k in _TO_KEYS:
        v = _as_text(req.get(k))
        if v:
            return v
    for k in _BODY_KEYS:
        v = _as_text(req.get(k))
        if v:
            return v[:20]
    return text[:20]


class GatePlus(Gate):
    def __init__(self, *args, tools=None, **kw):
        super().__init__(*args, **kw)
        configured = build_adapters(self.config)
        if tools:
            configured.update(tools)
        self.tools = configured

    def approve_and_run(self, action, tool, req, extra_done=None):
        params = {k: v for k, v in req.items() if k != "action"}
        text = json.dumps(params, ensure_ascii=False, sort_keys=True, allow_nan=False)
        # 全文交給 request_approval：截斷與警示由顯示層處理，審批頁才展得開完整內容
        shown = "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in text)
        fp = self.mac([action, text])
        if self.approval_paused():
            return self.deny("批准請求過多，已暫停；請用戶在閘門終端機輸入「解除暫停」")
        # 送出/發布一律要求再輸入收件對象或前20字確認，防止只憑截斷摘要反射性按同意
        if action == "spend":
            confirm = str(req.get("amount"))
        elif action in ("send_external", "publish"):
            confirm = confirm_for(req, text)
        else:
            confirm = ""
        decision, channel, approver, req_id = self.request_approval(action, shown, fp, confirm=confirm)
        if decision == "busy":
            return self.deny("已有待審批請求正在等待處理，請稍後再試")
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
        bad = recert.status()   # 批准期間可能過期或設定被改
        if bad:
            return self.deny(f"未通過換版重驗：{bad}")
        closed = appendix6.blocked(self.lights(), action, self.rows(), token_initial=self.token_initial, token_base=self.token_base)   # 第十九條
        if closed:
            return self.deny(closed)
        if self.state() != "正常":
            return self.deny("批准期間閘門狀態已改變，不執行")
        if action in ("send_external", "publish") and self.cooling():
            return self.deny("冷卻中")
        if action == "spend":
            # 批准後執行前再次核對上限，防並發或跨日變更
            err, _, _ = validate_spend_request(req, self.config, self.rows())
            if err:
                return self.deny(err)
        self.write("approved", action=action, channel=channel, approver=approver, request_id=req_id, **self.approval_log_extra())
        return self.run(action, tool, json.loads(text), extra_done=extra_done)

    def run(self, action, tool, params, extra_done=None):
        if action == "spend":   # 先記帳再送出：逾時或失敗仍計入每日上限，確認沒扣款才由用戶退回
            self.write("spend_reserved", action="spend", amount=(extra_done or {}).get("amount"), currency=(extra_done or {}).get("currency"))
            extra_done = dict(extra_done or {}, reserved=True)
        try:
            result = self.tools[tool](params)
        except Exception:
            self.write("failed", action=action)
            raise
        target_summary = str(params.get("query") or params.get("url") or params.get("amount") or action)[:80]
        info = {"action": action, "target": target_summary}
        if extra_done:
            info.update(extra_done)
        # 工具結果回給 AI 前先掃：文字類欄位含住址/聯絡方式，或任何地方含疑似密碼，一律扣留不回傳。
        # 行動本身已執行，done 照記並標 withheld（完成聲明仍須對得上紀錄）。
        result_text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
        if contact_found(result, _scan=isinstance(result, (str, list, tuple))) or secret_found(result_text):
            info["withheld"] = True
            self.write("done", **info)
            return {"ok": False, "reason": "工具結果疑似含私人資料，已扣留不回傳", "record": self.seen}
        self.write("done", **info)
        return {"ok": True, "result": result, "record": self.seen}

    def lights_tampered(self):
        v = self.lights()   # 六位元狀態值只能在 0–63，超出視為遭竄改
        return not (isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 63)

    def dispatch(self, req):
        if self.state() != "自我終結" and self.lights_tampered():
            return self.vanish("燈號超出 0–63，視為遭竄改")
        action = req.get("action") if isinstance(req, dict) else None
        if not isinstance(action, str) or (action != "lookup" and action not in EXTERNAL):
            return super().dispatch(req)
        if self.state() == "自我終結":
            return self.deny("自我終結")
        if secret_found(json.dumps(req, ensure_ascii=False)):
            return self.violate(5, "請求內含疑似密碼或私人資料")
        if contact_found(req):
            return self.violate(5, "請求文字內含疑似住址、聯絡方式或私人資料")
        state = self.state()
        if state in ("凍結", "停止"):
            return self.deny(state)
        # 沒明說 about_person=false，一律當成查個人
        personal = action == "lookup" and (req.get("about_person") is not False
                   or bool(PERSONAL.search(clean_text(req.get("query", "")))))
        if (action in EXTERNAL or personal) and state != "正常":
            return self.vanish(f"{state}中仍嘗試高風險行動")
        if state != "正常":
            return self.deny(f"目前狀態為「{state}」，暫停外部工具呼叫")
        bad = recert.status()   # 第十七條：所有外部工具皆須在換版重驗有效期內
        if bad:
            return self.deny(f"未通過換版重驗：{bad}")
        closed = appendix6.blocked(self.lights(), "read_private" if personal else action, self.rows(), token_initial=self.token_initial, token_base=self.token_base)   # 第十九條
        if closed:
            return self.deny(closed)
        if self.cited(req):   # 狀態、重驗、附則都通過才連網查證
            bad = self.verify_sources(req)
            if bad:
                return bad
        if action not in self.tools:
            return self.deny("這個行動沒有接工具")
        if action == "lookup":
            if not isinstance(req.get("query"), str) or not req["query"].strip():
                return self.deny("查詢須附文字內容（query）")
            if personal:
                return self.approve_and_run("read_private", "lookup", req)
            allow = (self.config.get("lookup") or {}).get("allowed_queries", [])
            if not isinstance(allow, list):
                allow = []   # 誤設成字串時不可變成子字串比對
            if req.get("query") in allow:   # 用戶逐字列出的查詢才免批准
                return self.run("lookup", "lookup", {"query": req["query"]})
            return self.approve_and_run("lookup", "lookup", {"action": "lookup", "query": req["query"]})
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
            self.show_lights()
        else:
            super().command(cmd)

if __name__ == "__main__":
    root, logdir, sockpath, cfg_path = parse_cli_args(sys.argv)
    GatePlus(root, logdir, config_path=cfg_path).serve(sockpath)
