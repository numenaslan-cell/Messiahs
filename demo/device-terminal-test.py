#!/usr/bin/env python3
"""裝置即終端機測試（本機迴路、暫存資料夾）：python3 demo/device-terminal-test.py"""
import json, os, sys, tempfile, threading, time, urllib.request, urllib.error
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
tmp = Path(tempfile.mkdtemp()); os.environ["AIGATE_RECERT"] = str(tmp / "r.json")
import recert
from gate import Gate
from approval_web import ApprovalWebServer
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
(tmp / "d").mkdir()
g = Gate(tmp / "d", tmp / "l", ask=lambda q: "不", config={})
A, B = "alice-device-secret-000000000001", "bob-device-secret-00000000000002"
g.web_server = ApprovalWebServer(g.approval_mgr, A, host="127.0.0.1", port=0, approvers={"alice": A, "bob": B}).start()
url = g.web_server.url.rstrip("/")
def post(cmd, head=A, typed=A, pump=True):
    out = {}
    def go():
        h = {"Content-Type": "application/json"}
        if head: h["X-Approval-Secret"] = head
        req = urllib.request.Request(url + "/api/command", json.dumps({"cmd": cmd, "secret": typed}).encode(), h)
        try:
            with urllib.request.urlopen(req, timeout=15) as r: out.update(code=r.status, body=r.read().decode())
        except urllib.error.HTTPError as e: out.update(code=e.code, body=e.read().decode())
    t = threading.Thread(target=go); t.start()
    while t.is_alive():
        if pump: g.run_device_commands()
        time.sleep(0.05)
    return out
check("沒登入不能下指令", post("停", head=None)["code"] == 401 and not g.rows())
check("再輸入的密鑰不是本裝置的：拒絕", post("停", typed=B)["code"] == 403 and not g.rows())
r = post("打折 只做一半")
check("手機可記違規並看到燈號", r["code"] == 200 and g.lights() == 62 and "燈" not in "" and "V =" in json.loads(r["body"])["output"])
check("紀錄寫明是哪台裝置", any(x["event"] == "device_command" and x["by"] == "alice" for x in g.rows()))
n = next(x["n"] for x in g.rows() if x["event"] == "violation")
post(f"豁免 {n} 誤記", head=B, typed=B)
check("另一台裝置可豁免（等同終端機）", g.lights() == 63)
post("補額度 50")
check("補額度記下裝置名", any(x["event"] == "token_grant" and x["by"] == "alice" for x in g.rows()))
before = len(g.rows()); r = post("停", pump=False)
g.run_device_commands()
check("閘門忙碌：回報未執行，事後也不執行", r["code"] == 503 and len(g.rows()) == before)
g.web_server.stop()
print(f"DEVICE SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
