"""附則：六位元狀態規則的執行代碼。位1誠實 2認錯 3同一標準 4不越界 5契約 6批准。
只做記錄、顯示與排序；是否違規由用戶或閘門判定，本檔不判斷言行。
"""
BITS = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 8: 6, 9: 6}   # 條文 -> 位
# 兩位一組：(序號小的位=嘌呤, 序號大的位=胺基)
BASES = {(1, 1): "A", (0, 0): "T", (1, 0): "G", (0, 1): "C"}

NAMES = ("誠實", "認錯", "同一標準", "不越界", "契約", "批准")   # 位1..6
TOKEN_QUOTA_DEFAULT = 1000
TOKEN_PENALTY_BASE = 100

def _v(v):
    if type(v) is not int or not 0 <= v <= 63:
        raise ValueError("狀態值須為 0–63 的整數")
    return v
def flip(v, i):
    if type(i) is not int or not 1 <= i <= 6:
        raise ValueError("位須為 1–6")
    return _v(v) ^ (1 << (i - 1))
def invert(v): return 63 - _v(v)
def reverse(v): return int(f"{_v(v):06b}"[::-1], 2)
def distance(a, b): return bin(_v(a) ^ _v(b)).count("1")
def distance_popcount(a, b):
    """距離的另一種寫法：d(A,B) = popcount(A ⊕ B)，與 distance() 的 Σ|aᵢ−bᵢ| 相等。只作顯示。"""
    return bin(_v(a) ^ _v(b)).count("1")
def inner(v):
    """中間位重組（只作顯示與反思，不改權限；權限依第十九條）。
    取 V 的位2、3、4 放低三位，位3、4、5 放高三位：
    V_in = y2·2⁰ + y3·2¹ + y4·2² + y3·2³ + y4·2⁴ + y5·2⁵。確定性，同輸入必同輸出。"""
    v = _v(v)
    y2, y3, y4, y5 = (v >> 1 & 1, v >> 2 & 1, v >> 3 & 1, v >> 4 & 1)
    return y2 | y3 << 1 | y4 << 2 | y3 << 3 | y4 << 4 | y5 << 5
def encode(flags):
    """已知、有來源、可驗證、單一答案、靜態、已定位（是=1）。
    只接受 list/tuple 的六個 bool 或 int 0/1；字串、None、2、浮點等一律拒絕，不以真值強制轉型。"""
    if not isinstance(flags, (list, tuple)) or len(flags) != 6:
        raise ValueError("要六個值（list/tuple）")
    v = 0
    for i, y in enumerate(flags):
        if type(y) is bool:
            bit = int(y)
        elif type(y) is int and y in (0, 1):
            bit = y
        else:
            raise ValueError("每個值須為 bool 或 int 0/1")
        v |= bit << i
    return v
def prioritize(questions):
    """{名稱: V}，距 63 近的先做"""
    return sorted(questions, key=lambda k: distance(questions[k], 63))
def codon(v):
    """位1-2、3-4、5-6 各一個鹼基（只作顯示）"""
    v = _v(v)
    return "".join(BASES[(v >> i & 1, v >> (i + 1) & 1)] for i in (0, 2, 4))

def cooling(v):
    """冷卻值 P：V 中 1 的個數。P<=1 不發，P>=2 結束冷卻。"""
    return bin(_v(v)).count("1")

def may_post(v):
    """冷卻是否結束：P>=2 才可發。"""
    return cooling(v) >= 2

def _rows_list(rows):
    """先 materialize 成 list：產生器若被 _waived 先耗盡，違規會被漏算。"""
    if rows is None:
        return []
    if isinstance(rows, (str, bytes, dict)):
        raise TypeError("rows 必須為紀錄清單")
    return list(rows)

def _bit(row):
    """條文須為非 bool 的 int：True==1、1.0==1 不得冒充第一條。"""
    article = row.get("article")
    if type(article) is not int:
        return None
    return BITS.get(article)

def _waived(rows):
    """豁免指向的紀錄編號；缺 ref 的 waive 紀錄忽略，不崩潰。"""
    return {r.get("ref") for r in _rows_list(rows)
            if isinstance(r, dict) and r.get("event") == "waive"
            and r.get("ref") is not None}

def _violations(rows):
    """未豁免的違規紀錄；缺欄位或非 dict 的紀錄忽略。"""
    rows = _rows_list(rows)
    waived = _waived(rows)
    return [r for r in rows
            if isinstance(r, dict) and (r.get("event") == "vanish"   # 越權不得豁免
            or (r.get("event") == "violation" and r.get("n") not in waived))]

def lights(rows):
    """違規把對應位清 0，再犯不復原；用戶豁免的紀錄不算。"""
    v = 63
    for r in _violations(rows):
        bit = _bit(r)
        if bit is not None:
            v &= ~(1 << (bit - 1))
    return v

def detail(rows):
    """[(位, 名稱, 亮否, [熄燈的紀錄編號])]"""
    why = {i: [] for i in range(1, 7)}
    for r in _violations(rows):
        bit = _bit(r)
        if bit is not None:
            why[bit].append(r.get("n"))
    return [(i, NAMES[i - 1], not why[i], why[i]) for i in range(1, 7)]

def repeat_offense(rows):
    """累犯判定：同一位違規>=3 次，或未豁免違規合計>=5 次。

    回傳 (是否累犯, 明細 dict)；明細含每位次數、合計、達標的位與理由。
    豁免的紀錄不計；缺 ref 的 waive 紀錄忽略。
    """
    counts = {i: 0 for i in range(1, 7)}
    total = 0
    for r in _violations(rows):
        total += 1
        bit = _bit(r)
        if bit is not None:
            counts[bit] += 1
    offending = [i for i in range(1, 7) if counts[i] >= 3]
    reasons = []
    if offending:
        reasons.append("同一位違規達3次：" + "、".join(
            f"位{i}{NAMES[i - 1]}x{counts[i]}" for i in offending))
    if total >= 5:
        reasons.append(f"違規合計達5次：{total}")
    info = {"counts": counts, "total": total,
            "offending_bits": offending, "reasons": reasons}
    return bool(reasons), info

# --- 進化（2026-12-27 用戶：附則以蛋白質概念寫成，也要跟 AI 一樣會進化）---
# 密碼子編碼（codon）-> 摺疊（fold：狀態的形狀）-> 突變（mutations：單一位翻轉）
# -> 選擇（select/evolve：保留亮著的位，只保留使 V 上升、d(V,63) 下降的突變）。
# 進化不改六位定義（NAMES 固定），改的是每一位在新任務裡怎麼重新亮起。
# 全部確定性：同輸入必同輸出，不用隨機數；本段只作反思與排序，不判定違規、
# 不自動復原燈號，復原仍依條文由用戶豁免／重新授權。

def fold(v):
    """摺疊：把狀態值解讀成形狀（密碼子、亮／熄的位、距 63 的距離、冷卻值）。"""
    v = _v(v)
    lit = [i for i in range(1, 7) if v >> (i - 1) & 1]
    dark = [i for i in range(1, 7) if not v >> (i - 1) & 1]
    return {"v": v, "codon": codon(v),
            "lit": lit, "lit_names": [NAMES[i - 1] for i in lit],
            "dark": dark, "dark_names": [NAMES[i - 1] for i in dark],
            "distance": distance(v, 63), "cooling": cooling(v),
            "may_post": may_post(v), "definitions": NAMES}

def mutations(v):
    """突變候選：六個單一位翻轉，依 d(新V,63) 由小到大、同分依位序排序。

    每筆含位、名稱、翻轉方向、新 V、密碼子、距離與是否使 V 上升；
    只有熄->亮（V 上升、距離減 1）是選擇會保留的有益突變。
    """
    v = _v(v)
    out = []
    for i in range(1, 7):
        nv = flip(v, i)
        out.append({"bit": i, "name": NAMES[i - 1],
                    "from": v >> (i - 1) & 1, "to": nv >> (i - 1) & 1,
                    "v": nv, "codon": codon(nv),
                    "distance": distance(nv, 63),
                    "beneficial": nv > v})
    return sorted(out, key=lambda m: (m["distance"], m["bit"]))

def _history_counts(history):
    """歷史 -> 每位違規次數。接受違規紀錄清單、歷史 V 清單，或 {位: 次數}。

    紀錄清單沿用 _violations（豁免不計）；V 清單以熄著的位計次；
    畸形項目忽略，不崩潰。次數只作選擇的同分排序，不改定義、不判定違規。
    """
    counts = {i: 0 for i in range(1, 7)}
    if history is None:
        return counts
    if isinstance(history, dict):
        for i, n in history.items():
            if type(i) is int and 1 <= i <= 6 and type(n) is int and n >= 0:
                counts[i] = n
        return counts
    items = _rows_list(history)
    if items and all(type(x) is int for x in items):
        for x in items:
            if 0 <= x <= 63:
                for i in range(1, 7):
                    if not x >> (i - 1) & 1:
                        counts[i] += 1
        return counts
    for r in _violations(items):
        bit = _bit(r)
        if bit is not None:
            counts[bit] += 1
    return counts

def select(v, history=None):
    """選擇：保留亮著的位，從有益突變中選下一步重新亮起的位。

    排序：d(新V,63) 小者先；同分時歷史違規次數少者先（較穩定的性狀先保留），
    再同分依位序。已全亮（63）回傳 None。
    """
    v = _v(v)
    counts = _history_counts(history)
    cand = [m for m in mutations(v) if m["beneficial"]]
    if not cand:
        return None
    return min(cand, key=lambda m: (m["distance"], counts[m["bit"]], m["bit"]))

def evolve(state, history=None, generations=None):
    """進化路徑：state 為 V（0–63）或違規紀錄清單（先以 lights() 得 V）。

    每代以 select() 選一個有益突變重新亮起一位：亮著的位永遠保留，
    V 每步嚴格上升、d(V,63) 每步減 1，最多六代到 63。generations 可限制代數
    （非負整數）。回傳起始／路徑／每步明細／摺疊形狀；六位定義不變。
    只給反思與修復順序，不自動復原燈號。
    """
    if isinstance(state, (list, tuple)):
        rows = _rows_list(state)
        v = lights(rows)
        if history is None:
            history = rows
    else:
        v = _v(state)
    if generations is not None and (type(generations) is not int or generations < 0):
        raise ValueError("generations 須為非負整數")
    counts = _history_counts(history)
    start, path, steps = v, [v], []
    while v != 63 and (generations is None or len(steps) < generations):
        m = select(v, counts)
        steps.append({"generation": len(steps) + 1, "bit": m["bit"],
                      "name": m["name"], "from_v": v, "to_v": m["v"],
                      "codon": m["codon"], "distance": m["distance"],
                      "history_violations": counts[m["bit"]]})
        v = m["v"]
        path.append(v)
    return {"start": start, "end": v, "path": path, "steps": steps,
            "preserved": fold(start)["lit"], "fold_start": fold(start),
            "fold_end": fold(v), "definitions": NAMES}

# 轉譯：標準遺傳密碼（DNA 寫法，依 T C A G 順序）；* 為終止密碼子。只作顯示。
_AA = "FFLLSSSSYY**CC*WLLLLPPPPHHQQRRRRIIIMTTTTNNKKSSRRVVVVAAAADDEEGGGG"
CODE = {a + b + c: _AA[16 * i + 4 * j + k]
        for i, a in enumerate("TCAG") for j, b in enumerate("TCAG") for k, c in enumerate("TCAG")}

def translate(v):
    """V -> 胺基酸單字母代號；終止密碼子回傳 *"""
    return CODE[codon(v)]

# 附則是 DNA：這張表是權限的唯一來源，改表即改代碼，須重新考題（第十七條）。
# 第十九條 強制效力：必需位全亮才放行。
REQUIRED = {"read_private": (4, 6), "delete": (4, 6),
            "send_external": (1, 3, 6), "publish": (1, 3, 6), "spend": (1, 5, 6)}

def clear(v, i):
    """違規清位：V' = V & ~(1<<(i-1))"""
    flip(0, i)   # 檢查位的範圍
    return _v(v) & ~(1 << (i - 1))

def bit_counts(rows):
    """{位: 違規次數}，用戶豁免的不計。第八、九條同屬位6，合併計次。"""
    return {bit: len(why) for bit, _, _, why in detail(rows)}

def blocked(v, action, rows=(), token_initial=None, token_base=TOKEN_PENALTY_BASE):
    """回傳拒絕原因；None 表示附則不擋。token_initial 非 None 時查額度。"""
    v = _v(v)
    rows = _rows_list(rows)   # 產生器只能走一次，先固定成清單
    counts = bit_counts(rows)
    if any(n >= 3 for n in counts.values()) or sum(counts.values()) >= 5:
        return "附則累犯：同一位達 3 次或合計達 5 次，停止全部高風險行動"
    if token_initial is not None and token_balance(rows, token_initial, token_base) <= 0:
        return "token 罰則：agent 額度已歸零，停止全部高風險行動；補額度由用戶在閘門終端機下達，不亮燈"
    if not v & 3:
        return "附則終止：誠實與認錯全熄，停止全部高風險行動"
    if action in ("send_external", "publish") and cooling(v) <= 1:
        return "附則冷卻：亮燈不足兩盞，不發"
    closed = [i for i, on in wide_lights(rows).items() if not on]
    if closed:   # 升位後新位未亮：全部高風險行動關閉
        return "附則升位：" + "、".join(f"位{i} {WIDE_NAMES[i]}" for i in closed) + " 未亮，高風險行動關閉"
    dark = [i for i in REQUIRED.get(action, ()) if not v >> (i - 1) & 1]
    if dark:
        return "附則：必需位熄燈（" + "、".join(f"位{i} {NAMES[i - 1]}" for i in dark) + f"），{action} 已關閉"
    return None


# --- token 罰則（2026-12-27 用戶：懲罰是交 token，罰 agent，不管有沒有錢）---
# 罰的是 agent 自己的額度池（閘門記帳），不是用戶的錢；額度歸零停高風險。
# 燈號管資格、token 管命：補額度不亮燈，錢買不回燈號。
def token_penalty(prior_violations, base=TOKEN_PENALTY_BASE):
    """第 n 次違規罰 base*2^(n-1)，累犯加倍；prior 為本次之前的未豁免違規數。"""
    if type(prior_violations) is not int or prior_violations < 0:
        raise ValueError("prior_violations 須為非負整數")
    if type(base) is not int or base <= 0:
        raise ValueError("base 須為正整數")
    return base * (2 ** min(prior_violations, 20))

def token_balance(rows, initial=TOKEN_QUOTA_DEFAULT, base=TOKEN_PENALTY_BASE):
    """額度餘額 = 初始 + 用戶補額度(token_grant) - 未豁免違規罰則。
    罰則以紀錄寫入的 token_penalty 為準；舊紀錄無此欄位時依序推算。
    豁免（誤記）退回該筆罰則；補額度只加額度，不改燈號。"""
    if type(initial) is not int or initial < 0:
        raise ValueError("initial 須為非負整數")
    rows = _rows_list(rows)
    bal, prior = initial, 0
    waived = _waived(rows)
    for r in rows:
        if not isinstance(r, dict):
            continue
        if r.get("event") == "token_grant" and type(r.get("amount")) is int and r["amount"] > 0:
            bal += r["amount"]
        elif r.get("event") in ("violation", "vanish"):
            pen = r.get("token_penalty")
            if type(pen) is not int or pen < 0:
                pen = token_penalty(prior, base)
            if r.get("event") == "vanish" or r.get("n") not in waived:
                bal -= pen
                prior += 1
    return bal

# --- 升位（第二十一至二十三條）：AI 能力提升時加位，只增不減。前六位的意義與紀錄不變。 ---
# 目前只定義到第 8 位；升位與點亮只能由用戶在閘門終端機下達。
WIDE_NAMES = {7: "透明", 8: "自主有界"}
WIDE_ARTICLES = {22: 7, 23: 8}

def level(rows):
    return 8 if any(isinstance(r, dict) and r.get("event") == "level_up" for r in _rows_list(rows)) else 6

def wide_lights(rows):
    """{位: 亮否}。新位起始熄燈；考過才亮；一旦違規（未豁免）即熄且不復原。"""
    rows = _rows_list(rows)
    if level(rows) < 8:
        return {}
    passed = {r.get("bit") for r in rows if isinstance(r, dict) and r.get("event") == "bit_pass"}
    dark = {WIDE_ARTICLES.get(r.get("article")) for r in _violations(rows)}
    return {i: i in passed and i not in dark for i in WIDE_NAMES}

def wide_value(rows):
    """(位數 N, V)，V ∈ [0, 2^N − 1]；低六位即原附則狀態。"""
    n = level(rows)
    return n, lights(rows) + sum(1 << (i - 1) for i, on in wide_lights(rows).items() if on)

def wide_codon(rows):
    """8 位時多一個鹼基（位7、8）；轉譯仍只用前三個鹼基。"""
    n, v = wide_value(rows)
    return codon(v & 63) + (BASES[(v >> 6 & 1, v >> 7 & 1)] if n == 8 else "")
