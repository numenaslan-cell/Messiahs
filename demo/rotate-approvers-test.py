#!/usr/bin/env python3
"""多批准者輪替審批密鑰：重啟後舊裝置密鑰不得再生效。以 root 在測試機執行（只用暫存資料夾）。"""
import json, os, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gate"))
from gate import Gate
from approval_web import load_approvers
ok = bad = 0
def check(n, c):
    global ok, bad
    ok, bad = ok + bool(c), bad + (not c); print("PASS" if c else "FAIL", n)
def put(p, s):
    p.write_text(s); os.chmod(p, 0o600)
tmp = Path(tempfile.mkdtemp()); (tmp / "d").mkdir()
a, b, top = tmp / "alice", tmp / "bob", tmp / "approval.secret"
put(a, "alice-old-device-secret-0001\n"); put(b, "bob-old-device-secret-000002\n"); put(top, "old-single-secret-0000000003\n")
web = {"enabled": False, "secret_file": str(top), "approvers": {"alice": {"secret_file": str(a)}, "bob": {"secret_file": str(b)}}}
cfg = tmp / "config.json"; put(cfg, json.dumps({"approval_web": web}))
g = Gate(tmp / "d", tmp / "log", ask=lambda q: "不", config_path=cfg)
old = {a.read_text().strip(), b.read_text().strip(), top.read_text().strip()}
check("輪替回報成功", g.rotate_approval_secret("test"))
after = json.loads(cfg.read_text())["approval_web"]          # 模擬重啟：重新讀設定檔
live = set(load_approvers(after).values())
check("重啟後舊裝置密鑰與舊單一密鑰全部失效", live and not (live & old))
check("重啟後只認新密鑰", live == {top.read_text().strip()})
check("設定檔不再列舊批准者", "approvers" not in after)
print(f"ROTATE-APPROVERS SUMMARY pass={ok} fail={bad}"); sys.exit(1 if bad else 0)
