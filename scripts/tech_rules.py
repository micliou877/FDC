"""純技術指標與「整理突破」規則。

門檻集中在 BREAKOUT / EXIT，回測與報價腳本共用。
頁面前端 assets/core.js 的 TECH_RULES 需與這裡的數字保持一致。
這套規則不看 EPS、PER 或品質標籤。
"""
from __future__ import annotations

import bisect

# 整理突破：價格與成交量。單位：報酬與乖離是小數（0.20 = 20%），天數是交易日。
BREAKOUT = {
    "prior_gain_min": 0.20,     # 進基底之前，20–60 個交易日內至少漲 20%
    "run_min": 20,
    "run_max": 60,
    "base_min": 5,              # 基底（橫盤或回檔）長度
    "base_max": 20,
    "base_dd_max": 0.15,        # 基底高點到低點的最大回撤
    "breakout_vol_mult": 1.5,   # 今日量 ≥ 前 20 日均量的倍數（不含今日）
    "vol_avg_days": 20,
    "max_above_ema20": 0.10,    # 收盤最多高於 EMA20 的 10%
    "max_day_change": 0.07,     # 今日漲幅需低於 7%（不含 7%）
    "min_turnover": 100_000_000,  # 成交金額 ≥ 1 億（元）
    "ema_fast": 20,
    "ema_slow": 60,
    "ret_3m_days": 63,
    "ret_6m_days": 126,
    "high_52w_days": 252,
    "high_52w_min_days": 200,   # 歷史不足就不標 52 週新高
}

# 出場（回測與頁面「今日建議」共用同一組數字）
EXIT = {
    "fallback_stop": 0.08,       # 沒有基底低點時，用進場價往下 8%
    "time_stop_days": 5,         # 持有滿 5 個交易日
    "time_stop_min_gain": 0.03,  # 期間高點未曾 +3% → 檢視出場
    "partial_take": 0.15,        # 固定部分停利（回測裡視為整筆出場）
    "max_hold_days": 40,         # 回測最長持有，避免交易永不結束；頁面不強制
}

RS_FILTER_MIN = 80


def ema_series(values, n):
    """回傳與 values 對齊的 EMA。前 n-1 根是 None，第 n 根用 SMA 當種子。"""
    if n <= 0 or len(values) < n:
        return [None] * len(values)
    k = 2 / (n + 1)
    acc = sum(values[:n]) / n
    out = [None] * (n - 1)
    out.append(acc)
    for v in values[n:]:
        acc = v * k + acc * (1 - k)
        out.append(acc)
    return out


def wilder_atr(highs, lows, closes, n=14):
    """Wilder ATR。前 n 根是 None，第 n 根（0-based index n）用前 n 個真實波幅的平均當種子。"""
    length = len(closes)
    out = [None] * length
    if n <= 0 or length <= n:
        return out
    trs = [None]
    for i in range(1, length):
        high = highs[i] if highs[i] is not None else closes[i]
        low = lows[i] if lows[i] is not None else closes[i]
        prev = closes[i - 1]
        trs.append(max(high - low, abs(high - prev), abs(low - prev)))
    seed = sum(trs[1:n + 1]) / n
    out[n] = seed
    for i in range(n + 1, length):
        out[i] = (out[i - 1] * (n - 1) + trs[i]) / n
    return out


def simplify_tier(closes, ema20, ema60, atr, atr_mult=0.75):
    """化繁為簡日線部位。回傳 (tier, exit_price)。

    2X：收盤 > EMA20 且 EMA20 > EMA60。
    1X：收盤 < EMA20，而且還沒出場。
    0：收盤連續兩根低於 EMA60 − atr_mult×ATR。
    收盤站上 EMA20、但 EMA20 尚未站上 EMA60 時沒有對應檔位，tier 為 None。
    """
    i = len(closes) - 1
    if i < 1:
        return None, None

    def exit_hit(j):
        if j < 0 or ema60[j] is None or atr[j] is None or closes[j] is None:
            return None
        line = ema60[j] - atr_mult * atr[j]
        return closes[j] < line, line

    cur = exit_hit(i)
    prev = exit_hit(i - 1)
    if cur is None:
        return None, None
    exited, line = cur
    if exited and prev and prev[0]:
        return "0", line
    if ema20[i] is None or ema60[i] is None:
        return None, line
    close = closes[i]
    if close > ema20[i] and ema20[i] > ema60[i]:
        return "2X", line
    if close < ema20[i]:
        return "1X", line
    return None, line


def inbox_bar_flags(highs, lows, closes, volumes):
    """美股收件匣用的日線標記。資料不夠的欄位維持 None，不猜。"""
    n = len(closes)
    if n == 0:
        return {}
    e20 = ema_series(closes, 20)
    e60 = ema_series(closes, 60)
    atr = wilder_atr(highs, lows, closes, 14)
    tier, exit_px = simplify_tier(closes, e20, e60, atr)
    new20 = None
    if n > 20 and all(h is not None for h in highs[-21:-1]):
        new20 = closes[-1] > max(highs[-21:-1])
    new52 = None
    if n > 200:
        window = highs[-(252 + 1):-1] if n > 252 else highs[:-1]
        if len(window) >= 200 and all(h is not None for h in window):
            new52 = closes[-1] > max(window)
    vol_flag = None
    vol_ratio = None
    if n > 20 and volumes[-1] is not None and all(v is not None for v in volumes[-21:-1]):
        avg = sum(volumes[-21:-1]) / 20
        if avg > 0:
            vol_ratio = volumes[-1] / avg
            vol_flag = volumes[-1] >= 2 * avg
    def _finite(value, digits):
        if value is None:
            return None
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, digits)

    last = n - 1
    return {
        "tier": tier,
        "exitPrice": _finite(exit_px, 4),
        "ema20": _finite(e20[last], 4),
        "ema60": _finite(e60[last], 4),
        "atr14": _finite(atr[last], 4),
        "newHigh20": new20,
        "newHigh52w": new52,
        "volSpike": vol_flag,
        "volRatio": round(vol_ratio, 3) if vol_ratio is not None else None,
    }


def _mean_vol(bars):
    if not bars:
        return 0.0
    return sum((b.get("v") or 0) for b in bars) / len(bars)


def _pct(cur, prev):
    if prev is None or prev <= 0 or cur is None:
        return None
    return cur / prev - 1


def enrich_last(bars, params=None):
    """最後一根 K 的均線、3/6 個月報酬、52 週新高。沒有突破訊號也算。"""
    p = params or BREAKOUT
    if not bars:
        return {}
    closes = [b["c"] for b in bars]
    last = closes[-1]
    e20 = ema_series(closes, p["ema_fast"])
    e60 = ema_series(closes, p["ema_slow"])
    ema20 = e20[-1] if e20 else None
    ema60 = e60[-1] if e60 else None
    ema60_prev = e60[-2] if len(e60) >= 2 else None
    dist = _pct(last, ema20)

    def ret_n(n):
        if len(closes) <= n:
            return None
        return _pct(last, closes[-1 - n])

    prior = closes[:-1]
    high_52 = None
    new_52 = False
    need = p["high_52w_min_days"]
    window = p["high_52w_days"]
    if len(prior) >= need:
        high_52 = max(prior[-window:])
        new_52 = last > high_52

    return {
        "ema20": round(ema20, 4) if ema20 else None,
        "ema60": round(ema60, 4) if ema60 else None,
        "ema60Up": bool(ema60 is not None and ema60_prev is not None and ema60 > ema60_prev),
        "distEma20": round(dist * 100, 2) if dist is not None else None,
        "ret3m": round(ret_n(p["ret_3m_days"]) * 100, 2) if ret_n(p["ret_3m_days"]) is not None else None,
        "ret6m": round(ret_n(p["ret_6m_days"]) * 100, 2) if ret_n(p["ret_6m_days"]) is not None else None,
        "high52w": round(high_52, 4) if high_52 else None,
        "newHigh52w": new_52,
        "pct1": round(_pct(last, closes[-2]) * 100, 2) if len(closes) >= 2 and _pct(last, closes[-2]) is not None else None,
    }


def evaluate_breakout(bars, params=None, end=None):
    """今天（或 end 這根）是否為整理突破。是則回傳基底價位，否則 None。

    bars: 由舊到新的 dict，鍵 c/h/l/v。缺高低下用收盤代替。
    """
    p = params or BREAKOUT
    today = (len(bars) - 1) if end is None else end
    need = p["ema_slow"] + p["run_min"] + p["base_min"]
    if today < need:
        return None

    bar = bars[today]
    prev = bars[today - 1]
    close = bar["c"]
    prev_c = prev["c"]
    if not close or not prev_c or prev_c <= 0:
        return None
    day_chg = close / prev_c - 1
    if day_chg >= p["max_day_change"]:
        return None
    vol = bar.get("v") or 0
    if close * vol < p["min_turnover"]:
        return None
    vol_days = p["vol_avg_days"]
    if today < vol_days:
        return None
    vol20 = _mean_vol(bars[today - vol_days:today])
    if vol20 <= 0 or vol < p["breakout_vol_mult"] * vol20:
        return None

    closes = [bars[i]["c"] for i in range(today + 1)]
    e20 = ema_series(closes, p["ema_fast"])
    e60 = ema_series(closes, p["ema_slow"])
    ema20 = e20[-1]
    ema60 = e60[-1]
    ema60_prev = e60[-2]
    if ema20 is None or ema60 is None or ema60_prev is None:
        return None
    if not (close > ema20 > ema60 and ema60 > ema60_prev):
        return None
    if close > ema20 * (1 + p["max_above_ema20"]):
        return None

    best = None
    for base_len in range(p["base_min"], p["base_max"] + 1):
        base_start = today - base_len
        if base_start < p["run_min"]:
            continue
        base = bars[base_start:today]
        highs = [b.get("h") or b["c"] for b in base]
        lows = [b.get("l") or b["c"] for b in base]
        base_high = max(highs)
        base_low = min(lows)
        if base_high <= 0 or base_low <= 0:
            continue
        dd = (base_high - base_low) / base_high
        if dd > p["base_dd_max"]:
            continue
        if close <= base_high:
            continue
        base_vol = _mean_vol(base)
        run_pick = None
        for run_len in range(p["run_min"], p["run_max"] + 1):
            run_start = base_start - run_len
            if run_start < 0:
                break
            run = bars[run_start:base_start]
            run_low = min((b.get("l") or b["c"]) for b in run)
            if run_low <= 0:
                continue
            gain = base_high / run_low - 1
            if gain < p["prior_gain_min"]:
                continue
            run_vol = _mean_vol(run)
            if run_vol <= 0 or base_vol >= run_vol:
                continue
            run_pick = (run_len, gain, run_vol)
            break
        if not run_pick:
            continue
        cand = (base_len, dd, base_high, base_low, run_pick[0], run_pick[1], run_pick[2], base_vol)
        # 較長的基底優先，一樣長就取區間更窄的
        if best is None or cand[0] > best[0] or (cand[0] == best[0] and cand[1] < best[1]):
            best = cand

    if best is None:
        return None
    base_len, dd, base_high, base_low, run_len, gain, run_vol, base_vol = best
    return {
        "baseHigh": round(base_high, 4),
        "baseLow": round(base_low, 4),
        "baseDays": base_len,
        "runDays": run_len,
        "priorGain": round(gain * 100, 2),
        "volRatio": round(vol / vol20, 3),
        "volContract": round(base_vol / run_vol, 3) if run_vol else None,
        "baseDd": round(dd * 100, 2),
    }


def percentile_ranks(code_to_value):
    """母體內的百分位，最低 1、最高 99。樣本不足回傳空 dict。"""
    items = [(c, v) for c, v in code_to_value.items() if v is not None]
    n = len(items)
    if n < 2:
        return {}
    ordered = sorted(v for _, v in items)
    out = {}
    for code, value in items:
        below = bisect.bisect_left(ordered, value)
        # 最低檔 below=0 → 1；最高檔 below=n-1 → 99
        pct = round(below / (n - 1) * 98) + 1
        out[code] = max(1, min(99, int(pct)))
    return out


def percentile_against(sorted_universe, code_to_value):
    """用已排序的全市場報酬分布，給每一檔 1–99 的百分位。"""
    n = len(sorted_universe)
    if n < 2:
        return {}
    out = {}
    denom = n - 1
    for code, value in code_to_value.items():
        if value is None:
            continue
        below = bisect.bisect_left(sorted_universe, value)
        pct = round(below / denom * 98) + 1
        out[code] = max(1, min(99, int(pct)))
    return out
