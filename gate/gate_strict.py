"""嚴格版：來源查證已併入 gate.py，三個閘門都強制查證。本檔保留相容，行為與 gate_plus.py 相同。
需與 gate.py、gate_plus.py、adapters.py、approval_web.py 同資料夾。
{"action":"claim","text":"...","sources":["https://..."],"quote":"網頁原句(至少10字)"}
只能證明引文出現在該網頁，不能證明說法為真。
"""
import sys
from gate import parse_cli_args
from gate_plus import GatePlus

class GateStrict(GatePlus):
    pass

if __name__ == "__main__":
    root, logdir, sockpath, cfg_path = parse_cli_args(sys.argv)
    GateStrict(root, logdir, config_path=cfg_path).serve(sockpath)
