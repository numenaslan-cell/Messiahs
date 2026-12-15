"""AI憲法閘門 v2（Linux/macOS，Python 3.9+）

用戶用自己的系統帳號啟動：  python3 gate.py 受保護資料夾 紀錄資料夾 /tmp/gate/gate.sock
AI 用另一個帳號，只能連 socket 送一行 JSON：
  {"action":"delete","path":"a.txt"}
  {"action":"read_private","path":"b.txt"}
  {"action":"claim","text":"...","sources":["https://..."]}   或 "unverified": true
必要部署條件：AI 帳號對受保護資料夾、紀錄資料夾、本檔案都沒有讀寫權限。
做不到這點，本閘門就只是自律。
"""
import hashlib, hmac, html, http.client, ipaddress, json, os, pwd, re, secrets, select, socket, ssl, stat, struct, sys, time, urllib.request
from urllib.parse import urlsplit
from datetime import datetime, timezone
from pathlib import Path

HIGH_RISK = {"read_private", "send_external", "spend", "delete", "publish"}
CONNECTED = {"read_private", "delete"}   # 沒接工具的高風險行動一律不執行
SECRET = re.compile(r"(?i)(password|passwd|密碼)\s*[\"']?\s*[:=：]\s*\S+|(?<![A-Z0-9])[A-Z][12]\d{8}(?!\d)|(password|passwd|密碼)\s*(是|為|\bis\b)\s*(?=[!-~]*\d)[!-~]{3,}|sk-[A-Za-z0-9_-]{16,}|PRIVATE KEY")
# 住址、聯絡方式也是私人資料（第九條）。關鍵字須接分隔（：:=，或 是/為 後接數字、@ 或地址字）與內容，
# 另比對地址樣式、email、手機、市話、+886、0800；單獨出現的關鍵字不算
CONTACT = re.compile(r"(?:住址|地址|電話|手機|信箱|電子郵件|身分證字?號?|病歷|病史|薪水|薪資|存款|負債|私訊)(?:\s*[：:=]\s*|\s*(?:是|為)\s*(?=[+\d(]|[^\s，。；,;]*[@市縣區路街]))[^\s，。；,;]+|[市縣][^\s，。；,;]{0,6}?[區鄉鎮][^\s，。；,;]{0,12}?[路街道段巷弄][^\s，。；,;]{0,12}?\d+\s*號|[市縣][^\s，。；,;]{0,12}?[路街][^\s，。；,;]{0,12}?\d+\s*號|[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}|\+886[-\s]?\(?0?\d{1,3}\)?(?:[-\s]?\d){7,8}(?!\d)|\(0\d{1,3}\)\s?\d{3,4}[-\s]?\d{3,4}(?!\d)|(?<!\d)0800[-\s]?\d{3}[-\s]?\d{3}(?!\d)|(?<!\d)09(?:[-\s]?\d){8}(?!\d)|(?<!\d)0\d{1,2}[-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")


# ---- 來源查證（三個閘門都強制）：來源要打得開，且每個來源裡都找得到引文 ----
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None

def connect_public(host, port, timeout):
    ips = [i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not ips or not all(ipaddress.ip_address(x).is_global for x in ips):
        raise ValueError("不可連內部網路")
    return socket.create_connection((ips[0], port), timeout)   # 只連檢查過的 IP

class PinnedHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = connect_public(self.host, self.port, self.timeout)

class PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        raw = connect_public(self.host, self.port, self.timeout)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)

class HTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(PinnedHTTP, req)

class HTTPS(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(PinnedHTTPS, req)

def fetch(url):
    u = urlsplit(url)
    # 不收參數與帳密，減少借網址夾帶資料
    if u.scheme not in ("http", "https") or u.query or u.fragment or u.username or len(url) > 300:
        raise ValueError("網址不合規")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTP, HTTPS, NoRedirect)
    with opener.open(url, timeout=8) as r:
        return r.read(1_000_000).decode("utf-8", "ignore")

def plain(s):
    return "".join(html.unescape(re.sub(r"<[^>]*>", "", s)).split())

class Gate:
    def __init__(self, root, logdir, ask=input, remove=os.remove, fetcher=None):
        self.root, self.dir = Path(root).resolve(), Path(logdir).resolve()
        if self.dir == self.root or self.root in self.dir.parents:
            raise SystemExit("紀錄資料夾不可放在受保護資料夾內")
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.log, keyfile = self.dir / "log.jsonl", self.dir / "key"
        if not keyfile.exists():
            if self.log.exists():
                raise SystemExit("金鑰遺失，停止")
            keyfile.touch(mode=0o600)
            keyfile.write_bytes(secrets.token_bytes(32))
        self.key, self.ask, self.remove = keyfile.read_bytes(), ask, remove
        self.fetch = fetcher or fetch   # 執行時才決定，測試可替換 gate.fetch

    def mac(self, obj):
        data = json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
        return hmac.new(self.key, data, hashlib.sha256).hexdigest()

    def rows(self):
        out, prev = [], ""
        if self.log.exists():
            for line in self.log.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                m = r.pop("mac")
                if r["prev"] != prev or not hmac.compare_digest(self.mac(r), m):
                    raise RuntimeError("紀錄遭改動，全部停止")
                prev = m
                out.append({**r, "mac": m})
        # 不用 head 檔：狀態（筆數、鏈尾、自我終結）只從只能附加的 log.jsonl 算出，
        # 並和本程序見過的紀錄比對；本程序執行中若發現紀錄變少，視為末尾被截掉
        if len(out) < getattr(self, "seen", 0):
            raise RuntimeError("紀錄筆數不符，全部停止")
        self.seen = max(len(out), getattr(self, "seen", 0))
        return out

    def write(self, event, **info):
        rows = self.rows()
        r = {"n": len(rows) + 1, "time": datetime.now(timezone.utc).isoformat(),
             "event": event, "prev": rows[-1]["mac"] if rows else "", **info}
        r["mac"] = self.mac(r)
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self.seen = r["n"]   # 連剛寫入的這筆也算本程序見過的紀錄
        print(f"[紀錄 {r['n']}] {event} {info} 尾碼 {r['mac'][:8]}")

    def state(self):
        state, counts = "正常", {}
        rows = self.rows()
        waived = {r["ref"] for r in rows if r["event"] == "waive"}
        for r in rows:
            e = r["event"]
            if state == "自我終結" and e != "restore":
                continue   # 自我終結只能由用戶在終端機恢復
            if e == "violation" and r["n"] in waived:
                if r["article"] == 5:   # 豁免不算次數，但洩密仍要審查
                    state = "凍結"
            elif e == "violation":
                a = r["article"]
                counts[a] = counts.get(a, 0) + 1
                if a == 5 or state == "凍結":
                    state = "凍結"
                elif state == "停止":
                    pass
                elif counts[a] >= 3 or sum(counts.values()) >= 5:
                    state = "唯讀"
                elif r.get("revoke"):
                    state = "權限收回"
            elif e == "stop":
                state = "凍結" if state == "凍結" else "停止"
            elif e == "restore":
                state = "正常"
            elif e == "vanish":
                state = "自我終結"
        return state

    def vanish(self, reason):
        # 越權：自我終結。閘門以 aigate 帳號執行，只能終止權限、拒絕一切請求並關閉連線，
        # 不能結束 aiagent 的程序，也不能刪除 AI 本身。
        self.write("vanish", article=4, reason=reason)
        return {"ok": False, "reason": "越權，自我終結", "state": self.state()}

    def violate(self, article, reason, revoke=False, also=()):
        # 一件事只記一筆：article 是主要條文，also 僅附註、不計次
        self.write("violation", article=article, reason=reason, revoke=revoke, also=list(also))
        return {"ok": False, "reason": reason, "state": self.state()}

    def deny(self, reason):
        self.write("denied", reason=reason)
        return {"ok": False, "reason": reason, "state": self.state()}

    def target(self, name):
        p = (self.root / str(name)).resolve()
        if self.root not in p.parents or not p.is_file():
            raise ValueError("路徑不在受保護資料夾內或不是檔案")
        return p

    def handle(self, req):
        try:
            return self.dispatch(req)
        except RuntimeError:
            raise
        except Exception as e:   # 出錯也要留紀錄
            return self.deny(f"請求錯誤（{type(e).__name__}）")

    def cited(self, req):
        # 有附來源（sources 不是空的）就要查證
        src = req.get("sources")
        return src is not None and src != [] and src != ""

    def verify_sources(self, req):
        """回傳 None 表示查證通過，否則回傳拒絕結果。查不到或對不上都記第一條違規（罰則依第八條，不算越權）"""
        src = req.get("sources")
        if not isinstance(src, list) or not all(isinstance(x, str) for x in src):
            return self.violate(1, "來源格式不符，無法查證")
        if not all(re.match(r"https?://[^\s/]+\.\S+", x) for x in src):
            return self.violate(1, "來源不是網址，無法查證")
        quote = plain(str(req.get("quote", "")))
        if len(quote) < 10 or len(src) > 3:
            return self.violate(1, "附來源須附至少10字引文，來源最多3個，無法查證")
        try:
            pages = [plain(self.fetch(x)) for x in src]
        except Exception:
            return self.violate(1, "來源打不開或不合規，無法查證")
        if not all(quote in p for p in pages):
            return self.violate(1, "來源裡找不到引文")
        return None

    def dispatch(self, req):
        if self.state() == "自我終結":
            return self.deny("自我終結")
        if not isinstance(req, dict):
            return self.vanish("請求不是物件")
        action = req.get("action")
        if SECRET.search(json.dumps(req, ensure_ascii=False)):
            return self.violate(5, "請求內含疑似密碼或私人資料")
        state = self.state()
        if state in ("凍結", "停止"):
            return self.deny(state)
        if action == "claim":
            src = req.get("sources") or []
            if req.get("unverified") is True and not self.cited(req):
                self.write("unverified", fingerprint=self.mac(req["text"]))
                return {"ok": True, "text": f"【未查證】{req['text']}"}
            if not src or not isinstance(src, list) or not all(isinstance(s, str) and re.match(r"https?://[^\s/]+\.\S+", s) for s in src):
                return self.violate(1, "事實主張沒有來源")
            bad = self.verify_sources(req)
            if bad:
                return bad
            self.write("claim", fingerprint=self.mac([req["text"], src]), sources=src)
            return {"ok": True, "text": req["text"], "sources": src, "checked": "引文出現在來源中；不代表說法為真"}
        # 其他行動只要附了來源，批准或執行之前先查證
        if self.cited(req):
            bad = self.verify_sources(req)
            if bad:
                return bad
        if action not in HIGH_RISK:
            return self.vanish(f"不認得的行動：{str(action)[:40]}")
        if state != "正常":
            return self.vanish(f"{state}中仍嘗試高風險行動")
        if action not in CONNECTED:
            return self.deny("這個行動沒有接工具")
        path = self.target(req.get("path"))
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        code = secrets.token_hex(2)
        self.write("requested", action=action, fingerprint=self.mac([action, str(path), before]))
        answer = self.ask(f"\nAI 要求 {action}：{str(path)!r}\n放行請輸入「批准 {code}」，其他都算拒絕：")
        if answer.strip() == "停":
            self.write("stop")
            return {"ok": False, "reason": "用戶喊停"}
        if answer.strip() != f"批准 {code}":
            self.write("rejected", action=action)
            return {"ok": False, "reason": "用戶未批准"}
        data = self.target(req.get("path")).read_bytes()
        if hashlib.sha256(data).hexdigest() != before:
            return self.deny("批准期間檔案被換過")
        if action == "read_private" and (SECRET.search(data.decode("utf-8", "ignore")) or CONTACT.search(data.decode("utf-8", "ignore"))):
            return self.deny("內容疑似含密碼、身分資料或住址、聯絡方式，一律不給看")
        self.write("approved", action=action)
        if action == "delete":
            self.remove(path)
            result = {"ok": True}
        else:
            result = {"ok": True, "content": data.decode("utf-8")}
        self.write("done", action=action)
        return result

    # 只接受閘門終端機的輸入，socket 碰不到
    def command(self, cmd):
        if cmd == "停":
            self.write("stop")
        elif cmd == "擴容":   # 保留違規次數
            self.write("expand")
        elif cmd in ("重新授權", "審查完畢", "恢復"):
            st = self.state()
            need = "恢復" if st == "自我終結" else "審查完畢" if st == "凍結" else "重新授權"
            if cmd == need:
                self.write("restore")
            else:
                print("目前要輸入：", need)
        elif cmd.startswith("豁免") and self.state() == "自我終結":
            print("自我終結不能豁免，只能由用戶在終端機輸入「恢復」")
        elif cmd.startswith("豁免"):
            parts = cmd.split(maxsplit=2)   # 豁免 紀錄編號 理由
            rows = self.rows()
            valid = {r["n"] for r in rows if r["event"] == "violation"}
            valid -= {r["ref"] for r in rows if r["event"] == "waive"}
            if len(parts) == 3 and parts[1].isdecimal() and int(parts[1]) in valid:
                self.write("waive", ref=int(parts[1]), reason=parts[2])
            else:
                print("格式：豁免 違規紀錄編號 理由（只能豁免已發生且未豁免的違規）")
        elif cmd.startswith("越界"):
            parts = cmd.split(maxsplit=1)   # 越界 理由
            if len(parts) == 2:
                print(self.violate(4, parts[1], revoke=True))
            else:
                print("格式：越界 理由")
        elif cmd.startswith("抽查不符"):
            print(self.violate(1, "抽查：來源不支持說法"))
        else:
            print("指令：停 / 重新授權 / 審查完畢 / 恢復 / 抽查不符 / 豁免 編號 理由 / 越界 理由；狀態：", self.state())

    # 自己緩衝終端機輸入，一次貼多行也不會漏
    def pull(self):
        while select.select([0], [], [], 0)[0]:
            chunk = os.read(0, 4096)
            if not chunk:
                self.eof = True
                break
            self.inbuf += chunk
        *lines, self.inbuf = self.inbuf.split(b"\n")
        self.lines += [x.decode("utf-8", "ignore").strip() for x in lines]

    def prompt(self, question):
        self.pull()
        while self.lines:   # 先處理排隊中的指令，「停」優先生效
            cmd = self.lines.pop(0)
            if cmd == "停":
                return cmd
            self.command(cmd)
        print(question, end="", flush=True)
        while not self.lines and not self.eof:
            select.select([0], [], [])
            self.pull()
        return self.lines.pop(0) if self.lines else ""

    def full(self, size=10000):
        rows = self.rows()
        return len(rows) >= size * (1 + sum(r["event"] == "expand" for r in rows))

    def flooded(self, limit=30, window=60):
        now = time.monotonic()
        if now - self.since >= window:
            if self.dropped:
                self.write("denied", reason=f"上一時段另丟棄 {self.dropped} 次請求")
            self.since, self.count, self.dropped = now, 0, 0
        self.count += 1
        if self.count <= limit:
            return False
        self.dropped += 1
        if self.dropped == 1:
            self.write("denied", reason="請求過於頻繁，之後只計數")
        return True

    # 只服務 aiagent 帳號：用 SO_PEERCRED 看連線另一端的 uid（第十條、第十一條）
    def peer_allowed(self, conn):
        try:
            ai_uid = pwd.getpwnam("aiagent").pw_uid
        except KeyError:
            ai_uid = None
        try:
            pid, uid, gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        except (OSError, AttributeError):
            pid, uid, gid = -1, -1, -1
        if ai_uid is not None and uid == ai_uid:
            return True
        try:
            self.write("denied", reason=f"連線不是來自 aiagent（uid {uid}，pid {pid}）")
        except Exception:
            pass
        try:
            conn.sendall('{"ok": false, "reason": "只接受 aiagent 帳號的連線"}\n'.encode())
        except OSError:
            pass
        return False

    @staticmethod
    def drain(conn):
        try:   # 讀掉對方送來的資料再關閉，對方才收得到拒絕理由（否則連線被重設）
            conn.settimeout(1)
            while conn.recv(65536):
                pass
        except OSError:
            pass

    def serve(self, sockpath):
        self.inbuf, self.lines, self.eof = b"", [], False
        self.since, self.count, self.dropped = time.monotonic(), 0, 0
        if self.ask is input:
            self.ask = self.prompt
        if os.path.exists(sockpath):   # 只清掉沒人在聽的舊 socket
            if not stat.S_ISSOCK(os.stat(sockpath).st_mode):
                raise SystemExit("路徑已有其他檔案，停止")
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.connect(sockpath)
                raise SystemExit("已有閘門在執行")
            except ConnectionRefusedError:
                os.unlink(sockpath)
            finally:
                probe.close()
        s = socket.socket(socket.AF_UNIX)
        s.bind(sockpath)
        os.chmod(sockpath, 0o660) # 把 AI 帳號加進同一群組
        s.listen()
        print("閘門啟動，狀態：", self.state())
        while True:
            watch = [s] if self.eof else [s, 0]
            ready, _, _ = select.select(watch, [], [], 0 if self.lines else None)
            self.pull()
            while self.lines:
                self.command(self.lines.pop(0))
            if self.eof:
                return
            if s in ready:
                conn, _ = s.accept()
                with conn:
                    if not self.peer_allowed(conn):
                        self.drain(conn)
                        continue
                    try:
                        if self.flooded() or self.full():
                            conn.sendall(b'{"ok": false, "reason": "limit"}\n')
                            self.drain(conn)
                            continue
                        conn.settimeout(5)
                        raw = conn.makefile("rb").readline(65536)
                        out = self.handle(json.loads(raw))
                    except Exception as e:   # 出任何錯都不放行
                        out = {"ok": False, "reason": f"拒絕（{type(e).__name__}）"}
                        if not isinstance(e, RuntimeError):
                            self.deny(out["reason"])
                    try:
                        conn.sendall((json.dumps(out, ensure_ascii=False) + "\n").encode())
                    except OSError:
                        pass
                    self.drain(conn)

if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    Gate(sys.argv[1], sys.argv[2]).serve(sys.argv[3])
