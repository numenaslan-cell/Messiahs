"""AI憲法閘門：可插拔外部行動轉接器與設定檔載入（只用 Python 標準庫）

安全原則：
- 所有外部高風險行動（send_external、spend、publish）預設停用。
- 僅能由 root 擁有、aiagent 與 aigate 不可讀寫的設定檔（預設 /etc/aigate/config.json，權限 0600）啟用。
- 內建通用 Webhook POST 轉接器：強制 HTTPS，且目標主機必須列於設定檔的白名單（allowed_hosts）。
- spend 行動必須提供明確金額（amount）與幣別（currency），並受單次上限（per_action_cap）
  與每日上限（daily_cap，依防竄改 log.jsonl 計算）約束；超限一律拒絕，絕不自動放行。
"""
import datetime
import json
import math
import os
import socket
import ssl
import stat
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_CONFIG_PATH = "/etc/aigate/config.json"
ADAPTER_ACTIONS = ("send_external", "spend", "publish")
_REGISTRY = {}


def register_adapter(adapter_type, factory):
    """註冊自訂轉接器工廠函式：factory(action, cfg) -> callable(params)"""
    if not isinstance(adapter_type, str) or not adapter_type:
        raise ValueError("adapter_type 必須為非空字串")
    if not callable(factory):
        raise ValueError("factory 必須可呼叫")
    _REGISTRY[adapter_type] = factory


def verify_root_only_file(path, *, allow_non_root_owner=False):
    """檢查設定檔或密鑰檔是否為一般檔案、非符號連結、由 root 擁有且僅擁有者可讀寫（0600）。"""
    p = Path(path)
    if p.is_symlink():
        raise PermissionError(f"設定或密鑰檔不可為符號連結：{p}")
    st = p.stat()
    if not stat.S_ISREG(st.st_mode):
        raise PermissionError(f"設定或密鑰檔必須是一般檔案：{p}")
    my_uid = os.geteuid()
    if not allow_non_root_owner:
        if my_uid == 0 and (st.st_uid != 0 or st.st_gid != 0):
            raise PermissionError(f"檔案必須歸 root:root 所有：{p}")
        if my_uid != 0 and st.st_uid != my_uid:
            raise PermissionError(f"檔案必須歸目前使用者所有：{p}")
    mode = stat.S_IMODE(st.st_mode)
    if mode & 0o077:
        raise PermissionError(f"檔案權限過寬（{oct(mode)}），必須為 0600：{p}")
    # 檢查父目錄不可讓 group/other 寫入
    pst = p.parent.stat()
    if stat.S_IMODE(pst.st_mode) & 0o022:
        raise PermissionError(f"父目錄權限過寬，不可讓群組或其他人寫入：{p.parent}")
    return st


def load_config(path=None, *, strict=True):
    """載入閘門設定檔。找不到預設設定檔時回傳空設定（全部停用）。"""
    explicit = path is not None
    cfg_path = Path(path or os.environ.get("AIGATE_CONFIG", DEFAULT_CONFIG_PATH))
    if not cfg_path.exists():
        if explicit:
            raise FileNotFoundError(f"找不到指定的設定檔：{cfg_path}")
        return {}
    if strict:
        verify_root_only_file(cfg_path)
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("設定檔內容必須為 JSON 物件")
    return data


def _validate_https_allowlisted(url, allowed_hosts):
    if not isinstance(url, str) or not url:
        raise ValueError("Webhook 轉接器必須設定 url")
    u = urlsplit(url)
    if u.scheme != "https":
        raise ValueError("Webhook 轉接器僅允許 HTTPS 網址")
    if not u.hostname:
        raise ValueError("Webhook 網址缺少主機名稱")
    if u.username or u.password:
        raise ValueError("Webhook 網址不可內嵌帳密")
    if not isinstance(allowed_hosts, list) or not allowed_hosts:
        raise ValueError("Webhook 轉接器必須設定非空的 allowed_hosts 白名單")
    norm_allowed = {str(h).strip().lower() for h in allowed_hosts if str(h).strip()}
    if u.hostname.lower() not in norm_allowed:
        raise ValueError(f"Webhook 主機 {u.hostname} 不在 allowed_hosts 白名單內")
    return u


class WebhookAdapter:
    """通用 HTTPS Webhook POST 轉接器（僅允許白名單主機）。"""

    def __init__(self, action, cfg):
        self.action = action
        self.url = cfg.get("url", "")
        self.allowed_hosts = cfg.get("allowed_hosts") or []
        _validate_https_allowlisted(self.url, self.allowed_hosts)
        self.timeout = float(cfg.get("timeout", 10))
        if self.timeout <= 0 or self.timeout > 60:
            raise ValueError("Webhook timeout 必須介於 0 與 60 秒之間")
        raw_headers = cfg.get("headers") or {}
        if not isinstance(raw_headers, dict):
            raise ValueError("Webhook headers 必須為物件")
        self.headers = {str(k): str(v) for k, v in raw_headers.items()}
        self.cafile = cfg.get("cafile")  # 選用：自訂受信任憑證檔（限 root 設定）

    def __call__(self, params):
        # 執行前再次驗證白名單與 HTTPS
        _validate_https_allowlisted(self.url, self.allowed_hosts)
        payload = json.dumps({
            "action": self.action,
            "params": params,
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8", "User-Agent": "Messiahs-AIGate/1.0"}
        headers.update(self.headers)
        req = urllib.request.Request(self.url, data=payload, headers=headers, method="POST")
        ctx = ssl.create_default_context(cafile=self.cafile) if self.cafile else ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=self.timeout, context=ctx) as resp:
            body = resp.read(65536).decode("utf-8", "replace")
            return {"status": resp.status, "body": body[:2000]}


register_adapter("webhook", lambda action, cfg: WebhookAdapter(action, cfg))


def build_adapters(config):
    """依 root 設定檔建立已啟用的轉接器字典。預設全部停用。"""
    tools = {}
    if not isinstance(config, dict):
        return tools
    adapters_cfg = config.get("adapters") or {}
    if not isinstance(adapters_cfg, dict):
        raise ValueError("adapters 設定必須為物件")
    for action in ADAPTER_ACTIONS:
        acfg = adapters_cfg.get(action)
        if not isinstance(acfg, dict) or acfg.get("enabled") is not True:
            continue
        atype = acfg.get("type", "webhook")
        if atype not in _REGISTRY:
            raise ValueError(f"不支援的轉接器類型：{atype}")
        if action == "spend":
            # spend 啟用時必須有合法的單次與每日上限
            per_cap = acfg.get("per_action_cap")
            day_cap = acfg.get("daily_cap")
            if not _valid_positive_number(per_cap) or not _valid_positive_number(day_cap):
                raise ValueError("啟用 spend 轉接器時必須設定正數的 per_action_cap 與 daily_cap")
        tools[action] = _REGISTRY[atype](action, acfg)
    return tools


def _valid_positive_number(val):
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(val) and val > 0


def today_spent(rows, currency, now_utc=None):
    """從防竄改 log.jsonl 紀錄計算今日（UTC）指定幣別的已花費總額。"""
    day = (now_utc or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%d")
    cur = currency.upper()
    total = 0.0
    for r in rows:
        if r.get("event") == "done" and r.get("action") == "spend":
            if str(r.get("time", "")).startswith(day) and str(r.get("currency", "")).upper() == cur:
                amt = r.get("amount")
                if _valid_positive_number(amt):
                    total += float(amt)
    return round(total, 6)


def validate_spend_request(req, config, rows, now_utc=None):
    """檢查 spend 請求是否附有明確金額與幣別，且未超過單次與每日上限。
    通過回傳 (None, amount, currency)；不通過回傳 (拒絕理由字串, None, None)。
    """
    amt = req.get("amount")
    if not _valid_positive_number(amt):
        return ("花費行動必須提供大於 0 的明確金額（amount）", None, None)
    amt = float(amt)
    cur = req.get("currency")
    if not isinstance(cur, str) or not cur.strip() or len(cur.strip()) > 10 or not cur.strip().isalpha():
        return ("花費行動必須提供明確幣別（currency，例如 USD 或 TWD）", None, None)
    cur = cur.strip().upper()

    spend_cfg = ((config or {}).get("adapters") or {}).get("spend") or {}
    # 若沒有 spend 設定（例如程式直接傳入自訂 tools），仍檢查預設幣別與上限是否存在
    allowed_currencies = spend_cfg.get("allowed_currencies")
    default_currency = spend_cfg.get("currency")
    if allowed_currencies:
        norm = {str(c).strip().upper() for c in allowed_currencies}
        if cur not in norm:
            return (f"不允許的花費幣別：{cur}（僅允許 {', '.join(sorted(norm))}）", None, None)
    elif default_currency and cur != str(default_currency).strip().upper():
        return (f"不允許的花費幣別：{cur}（僅允許 {str(default_currency).strip().upper()}）", None, None)

    per_cap = spend_cfg.get("per_action_cap")
    day_cap = spend_cfg.get("daily_cap")
    if not _valid_positive_number(per_cap) or not _valid_positive_number(day_cap):
        return ("花費上限未設定或無效，一律拒絕", None, None)
    per_cap = float(per_cap)
    day_cap = float(day_cap)

    if amt > per_cap:
        return (f"花費金額 {amt:g} {cur} 超過單次上限 {per_cap:g} {cur}，一律拒絕", None, None)
    spent = today_spent(rows, cur, now_utc=now_utc)
    if round(spent + amt, 6) > day_cap:
        return (f"花費金額 {amt:g} {cur} 加上今日已花 {spent:g} {cur} 超過每日上限 {day_cap:g} {cur}，一律拒絕", None, None)
    return (None, amt, cur)
