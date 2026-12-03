"""整理突破回測（純價格與成交量，不看品質標籤）。

既有 market_history.json 只累積約 40 個交易日，quotes.json 也沒有完整日線，
都不夠回測 2–3 年。這支腳本改向 Yahoo Finance 抓 FDC 股池與加權指數 ^TWII 近 3 年日線
（免金鑰），快取在 scripts/backtest/.cache/，不會進 git。

用法：
  python scripts/backtest_breakout.py
  python scripts/backtest_breakout.py --offline    # 只用快取；沒有快取會說明缺什麼

規則與 scripts/tech_rules.py 的 BREAKOUT / EXIT 相同：
  進場：訊號日收盤確認後，下一個交易日收盤進場。
  大盤濾網：訊號日加權收盤低於自己的 60 日均線就不开新倉。
  停損：基底低點；若基底低點不低於進場價，改用進場價 -8%。
  時間停損：進場後 5 個交易日，最高價未曾 +3%，於第 5 日收盤出場。
  停利有兩套，分開統計：
    fixed15 — 最高價碰到 +15% 就出場（頁面上的「部分停利」在回測裡整筆結算）
    ema20   — 收盤跌破 EMA20 出場
  最長持有 40 個交易日。同一檔未出場前不重複進場。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from tech_rules import BREAKOUT, EXIT, evaluate_breakout, ema_series  # noqa: E402

DATA_JS = ROOT / "assets" / "data.js"
CACHE = ROOT / "scripts" / "backtest" / ".cache" / "breakout_prices.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
RANGE = "3y"
WORKERS = 6


def pool_codes():
    text = DATA_JS.read_text(encoding="utf-8")
    codes = sorted(set(re.findall(r'\{code:"(\d{4,6}[A-Z]?)"', text)))
    return [c for c in codes if not c.startswith("00")]


def _fetch_symbol(symbol):
    opener = urllib.request.build_opener()
    opener.addheaders = [("User-Agent", UA)]
    tz8 = timezone(timedelta(hours=8))
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range={RANGE}"
    try:
        with opener.open(url, timeout=25) as res:
            result = (json.loads(res.read().decode("utf-8")).get("chart") or {}).get("result") or []
    except Exception:
        return None
    if not result:
        return None
    chart = result[0]
    quote = ((chart.get("indicators") or {}).get("quote") or [{}])[0]
    ts = chart.get("timestamp") or []
    d, o, h, l, c, v = [], [], [], [], [], []
    for i, close in enumerate(quote.get("close") or []):
        if close is None or close <= 0 or i >= len(ts):
            continue
        hh = (quote.get("high") or [None])[i] if i < len(quote.get("high") or []) else None
        ll = (quote.get("low") or [None])[i] if i < len(quote.get("low") or []) else None
        oo = (quote.get("open") or [None])[i] if i < len(quote.get("open") or []) else None
        vv = (quote.get("volume") or [None])[i] if i < len(quote.get("volume") or []) else None
        d.append(datetime.fromtimestamp(ts[i], tz=tz8).strftime("%Y-%m-%d"))
        c.append(float(close))
        h.append(float(hh) if hh else float(close))
        l.append(float(ll) if ll else float(close))
        o.append(float(oo) if oo else float(close))
        v.append(float(vv) if vv else 0.0)
    if len(c) < 80:
        return None
    return {"d": d, "o": o, "h": h, "l": l, "c": c, "v": v}


def fetch_code(code):
    row = _fetch_symbol(f"{code}.TW") or _fetch_symbol(f"{code}.TWO")
    return code, row


def load_prices(offline):
    cached = {}
    if CACHE.exists():
        try:
            cached = json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            cached = {}
    codes = pool_codes()
    need = [c for c in codes if c not in cached]
    need_index = "^TWII" not in cached
    if offline and (need or need_index):
        print("快取不足，沒有辦法離線回測。", file=sys.stderr)
        print(f"  快取檔：{CACHE}", file=sys.stderr)
        print(f"  股池缺 {len(need)} 檔，加權指數 {'缺' if need_index else '有'}。", file=sys.stderr)
        print("  請在有網路的環境執行：python scripts/backtest_breakout.py", file=sys.stderr)
        print("  資料來源是 Yahoo Finance 日線（免 Token）。market_history.json 只有約 40 個交易日，不夠。", file=sys.stderr)
        sys.exit(2)
    if not offline and (need or need_index):
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        print(f"下載 {len(need)} 檔 + 加權指數，range={RANGE}")
        if need_index:
            idx = _fetch_symbol("%5ETWII")
            if not idx:
                print("加權指數 ^TWII 下載失敗，無法套用 60 日均線濾網", file=sys.stderr)
                sys.exit(2)
            cached["^TWII"] = idx
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futs = [pool.submit(fetch_code, c) for c in need]
            for i, fut in enumerate(as_completed(futs), 1):
                code, row = fut.result()
                if row:
                    cached[code] = row
                if i % 40 == 0:
                    CACHE.write_text(json.dumps(cached), encoding="utf-8")
                    print(f"  {i}/{len(need)}")
                    time.sleep(0.15)
        CACHE.write_text(json.dumps(cached), encoding="utf-8")
    got = [c for c in codes if c in cached]
    if len(got) < 50 or "^TWII" not in cached:
        print(f"歷史日線不足（個股 {len(got)}，加權 {'有' if '^TWII' in cached else '無'}）。", file=sys.stderr)
        sys.exit(2)
    return cached, got


def _bars(row):
    return [{"c": row["c"][i], "h": row["h"][i], "l": row["l"][i], "v": row["v"][i], "o": row["o"][i]} for i in range(len(row["c"]))]


def taiex_risk_off_flags(index_row):
    closes = index_row["c"]
    flags = []
    roll = 0.0
    for i, px in enumerate(closes):
        roll += px
        if i >= 60:
            roll -= closes[i - 60]
        if i >= 59:
            ma = roll / 60
            flags.append(px < ma)
        else:
            flags.append(False)
    return flags


def _stop_price(entry, base_low):
    if base_low and base_low < entry:
        return base_low
    return entry * (1 - EXIT["fallback_stop"])


def simulate_trade(bars, ema20, entry_i, base_low, mode):
    entry = bars[entry_i]["c"]
    stop = _stop_price(entry, base_low)
    target = entry * (1 + EXIT["partial_take"])
    peak = entry
    last_i = min(len(bars) - 1, entry_i + EXIT["max_hold_days"])
    for i in range(entry_i + 1, last_i + 1):
        b = bars[i]
        held = i - entry_i
        peak = max(peak, b["h"])
        if b["o"] <= stop:
            return i, b["o"], "stop"
        if mode == "fixed15" and b["o"] >= target:
            return i, b["o"], "target"
        if b["l"] <= stop and mode == "fixed15" and b["h"] >= target:
            return i, stop, "stop"
        if b["l"] <= stop:
            return i, stop, "stop"
        if mode == "fixed15" and b["h"] >= target:
            return i, target, "target"
        if held >= EXIT["time_stop_days"] and peak < entry * (1 + EXIT["time_stop_min_gain"]):
            return i, b["c"], "time"
        if mode == "ema20" and ema20[i] is not None and b["c"] < ema20[i]:
            return i, b["c"], "trail"
        if held >= EXIT["max_hold_days"]:
            return i, b["c"], "maxhold"
    return last_i, bars[last_i]["c"], "eod"


def collect_trades(prices, codes, use_market_filter, mode):
    idx = prices["^TWII"]
    idx_flag = {idx["d"][i]: taiex_risk_off_flags(idx)[i] for i in range(len(idx["d"]))}
    trades = []
    for code in codes:
        row = prices[code]
        bars = _bars(row)
        closes = [b["c"] for b in bars]
        ema20 = ema_series(closes, BREAKOUT["ema_fast"])
        dates = row["d"]
        busy_until = -1
        warmup = BREAKOUT["ema_slow"] + BREAKOUT["run_max"] + BREAKOUT["base_max"]
        for t in range(warmup, len(bars) - 1):
            if t <= busy_until:
                continue
            if use_market_filter and idx_flag.get(dates[t], False):
                continue
            bar = bars[t]
            prev_c = bars[t - 1]["c"]
            if not prev_c or bar["c"] / prev_c - 1 >= BREAKOUT["max_day_change"]:
                continue
            if bar["c"] * (bar.get("v") or 0) < BREAKOUT["min_turnover"]:
                continue
            vol20 = sum((bars[i].get("v") or 0) for i in range(t - 20, t)) / 20
            if vol20 <= 0 or (bar.get("v") or 0) < BREAKOUT["breakout_vol_mult"] * vol20:
                continue
            sig = evaluate_breakout(bars, end=t)
            if not sig:
                continue
            entry_i = t + 1
            if bars[entry_i]["c"] <= _stop_price(bars[entry_i]["c"], sig["baseLow"]):
                continue
            exit_i, exit_px, reason = simulate_trade(bars, ema20, entry_i, sig["baseLow"], mode)
            ret = exit_px / bars[entry_i]["c"] - 1
            trades.append({
                "code": code,
                "signal": dates[t],
                "entry": dates[entry_i],
                "exit": dates[exit_i],
                "ret": ret,
                "reason": reason,
            })
            busy_until = exit_i
    trades.sort(key=lambda x: x["entry"])
    return trades


def sequential_drawdown(trades):
    """單槽全倉：有持倉時跳過新訊號，依出場複利，用來算最大回撤。"""
    equity = 1.0
    peak = 1.0
    mdd = 0.0
    busy_until = ""
    taken = 0
    for tr in sorted(trades, key=lambda t: (t["entry"], t["code"])):
        if busy_until and tr["entry"] <= busy_until:
            continue
        equity *= 1 + tr["ret"]
        taken += 1
        if equity > peak:
            peak = equity
        dd = equity / peak - 1
        if dd < mdd:
            mdd = dd
        busy_until = tr["exit"]
    return mdd, taken


def summarize(trades, mdd):
    n = len(trades)
    if not n:
        return {"n": 0}
    rets = [t["ret"] for t in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    win_rate = len(wins) / n
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    expectancy = sum(rets) / n
    reasons = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    return {
        "n": n,
        "winRate": win_rate,
        "avgWin": avg_win,
        "avgLoss": avg_loss,
        "expectancy": expectancy,
        "maxDD": mdd,
        "ddTrades": None,
        "reasons": reasons,
        "first": trades[0]["signal"],
        "last": trades[-1]["signal"],
    }


def fmt_pct(x):
    return f"{x * 100:+.2f}%"


def print_report(label, stats):
    print(f"\n== {label} ==")
    if not stats.get("n"):
        print("沒有交易。")
        return
    print(f"樣本 {stats['n']} 筆　{stats['first']} → {stats['last']}")
    print(f"勝率 {stats['winRate'] * 100:.1f}%")
    print(f"平均獲利 {fmt_pct(stats['avgWin'])}　平均虧損 {fmt_pct(stats['avgLoss'])}")
    print(f"期望值 {fmt_pct(stats['expectancy'])}（每筆交易的平均報酬）")
    print(f"最大回撤 {fmt_pct(stats['maxDD'])}（單槽全倉 {stats.get('ddTrades', 0)} 筆；有持倉就跳過新訊號）")
    print("出場原因 " + "、".join(f"{k} {v}" for k, v in sorted(stats["reasons"].items())))


def main():
    parser = argparse.ArgumentParser(description="回測整理突破")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    prices, codes = load_prices(args.offline)
    span = prices["^TWII"]["d"]
    print(f"加權指數 {span[0]} → {span[-1]}（{len(span)} 根）　個股 {len(codes)}")
    if len(span) < 400:
        print("日線少於大約兩年，數字只供參考。", file=sys.stderr)
    for mode, title in (("fixed15", "固定 15% 停利"), ("ema20", "收盤跌破 EMA20 移動停利")):
        trades = collect_trades(prices, codes, use_market_filter=True, mode=mode)
        mdd, taken = sequential_drawdown(trades)
        stats = summarize(trades, mdd)
        stats["ddTrades"] = taken
        print_report(f"{title}＋大盤低於 60MA 不開新倉", stats)
    trades_nf = collect_trades(prices, codes, use_market_filter=False, mode="fixed15")
    mdd_nf, taken_nf = sequential_drawdown(trades_nf)
    stats_nf = summarize(trades_nf, mdd_nf)
    stats_nf["ddTrades"] = taken_nf
    print_report("對照：固定 15% 停利、不過濾大盤", stats_nf)


if __name__ == "__main__":
    main()
