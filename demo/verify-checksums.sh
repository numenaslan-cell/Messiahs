#!/bin/bash
# 核對 CONSTITUTION.md 附錄表格中的 SHA-256 與 repo 內執行代碼檔案是否一致。
# 用法：bash demo/verify-checksums.sh   或   ./install.sh verify-checksums
# 不需 root。任何一列不符、檔案缺少，或 gate/ 內的執行代碼檔案沒有列入表格，都算失敗。
set -u
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python3 - "$REPO_DIR" <<'PY'
import hashlib, pathlib, re, sys
repo = pathlib.Path(sys.argv[1])
text = (repo / "CONSTITUTION.md").read_text(encoding="utf-8")
start = text.find("\n## 附錄：執行代碼")
if start < 0:
    print("FAIL 找不到附錄"); print("CHECKSUM SUMMARY pass=0 fail=1"); sys.exit(1)
app = text[start + 1:]
nxt = re.search(r"^## ", app[3:], re.M)
if nxt:
    app = app[:nxt.start() + 3]
rows = []
for line in app.splitlines():
    if not line.startswith("|"):
        continue
    pm = re.search(r'\[\`(gate/[^\`]+)\`\]\(', line)
    hm = re.search(r'\`([0-9a-f]{64})\`', line)
    if pm and hm:
        rows.append((pm.group(1), hm.group(1)))
p = f = 0
listed = set()
for path, h in rows:
    listed.add(path)
    fp = repo / path
    if not fp.is_file():
        print(f"FAIL {path} 不存在"); f += 1; continue
    actual = hashlib.sha256(fp.read_bytes()).hexdigest()
    if actual == h:
        print(f"PASS {path} SHA-256 與附錄表格一致"); p += 1
    else:
        print(f"FAIL {path} SHA-256 不符（表格 {h}，實際 {actual}）"); f += 1
for fp in sorted(list((repo / "gate").glob("*.py")) + list((repo / "gate").glob("*.sh"))):
    rel = "gate/" + fp.name
    if rel not in listed:
        print(f"FAIL {rel} 沒有列入附錄表格"); f += 1
print(f"CHECKSUM SUMMARY pass={p} fail={f}")
sys.exit(0 if f == 0 and p > 0 else 1)
PY
