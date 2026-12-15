"""嚴格版：來源查證已併入 gate.py，三個閘門都強制查證。本檔保留相容，行為與 gate_plus.py 相同。
需與 gate.py、gate_plus.py 同資料夾。
{"action":"claim","text":"...","sources":["https://..."],"quote":"網頁原句(至少10字)"}
只能證明引文出現在該網頁，不能證明說法為真。
"""
import sys
from gate_plus import GatePlus

class GateStrict(GatePlus):
    pass

if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    GateStrict(sys.argv[1], sys.argv[2]).serve(sys.argv[3])
