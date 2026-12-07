"""整理突破規則的合成資料測試。不連網。

  python scripts/test_tech_rules.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tech_rules import (  # noqa: E402
    BREAKOUT,
    ema_series,
    evaluate_breakout,
    inbox_bar_flags,
    percentile_against,
    percentile_ranks,
    simplify_tier,
    wilder_atr,
)


def bar(c, v, h=None, l=None):
    return {"c": c, "h": c if h is None else h, "l": c if l is None else l, "v": v}


def build_pattern():
    bars = []
    # 長多頭，讓 EMA20 > EMA60 且 EMA60 仍在抬升
    price = 40.0
    for _ in range(160):
        price *= 1.004
        bars.append(bar(round(price, 4), 1_500_000, price * 1.005, price * 0.995))
    # 前段噴出：約 30 日 +30%，量較大
    for _ in range(30):
        price *= 1.009
        bars.append(bar(round(price, 4), 2_000_000, price * 1.008, price * 0.996))
    # 10 日基底：區間很窄、量縮
    base_prices = [price * x for x in (0.985, 0.99, 0.988, 0.993, 0.991, 0.989, 0.992, 0.99, 0.987, 0.99)]
    for px in base_prices:
        bars.append(bar(round(px, 4), 700_000, px * 1.004, px * 0.996))
    # 突破日：收盤站上基底高點、量能 1.5 倍以上、漲幅 < 7%、成交 > 1 億
    last = bars[-1]["c"]
    bo = last * 1.035
    bars.append(bar(round(bo, 4), 3_200_000, bo * 1.01, last * 0.998))
    return bars


def test_accepts_clean_pattern():
    sig = evaluate_breakout(build_pattern())
    assert sig is not None, "乾淨的整理突破應該入選"
    assert sig["baseDays"] >= BREAKOUT["base_min"]
    assert sig["baseDays"] <= BREAKOUT["base_max"]
    assert sig["priorGain"] >= 20
    assert sig["volRatio"] >= 1.5
    assert sig["baseLow"] < sig["baseHigh"]
    assert sig["volContract"] < 1


def test_rejects_chase():
    bars = build_pattern()
    bars[-1] = bar(bars[-2]["c"] * 1.09, 3_200_000)
    assert evaluate_breakout(bars) is None


def test_rejects_thin_volume():
    bars = build_pattern()
    last = bars[-1]
    bars[-1] = bar(last["c"], 100_000, last["h"], last["l"])
    assert evaluate_breakout(bars) is None


def test_rejects_no_break():
    bars = build_pattern()
    prev = bars[-2]["c"]
    bars[-1] = bar(prev * 1.002, 3_200_000, prev * 1.004, prev * 0.998)
    assert evaluate_breakout(bars) is None


def test_percentiles():
    ranks = percentile_ranks({"a": 1, "b": 2, "c": 3, "d": 10})
    assert ranks["a"] == 1
    assert ranks["d"] == 99
    assert ranks["a"] < ranks["b"] < ranks["c"] < ranks["d"]
    against = percentile_against([1, 2, 3, 10], {"z": 10, "y": 0})
    assert against["z"] == 99
    assert against["y"] == 1


def test_valuations_keep_previous_when_source_fails():
    from fetch_quotes import _apply_valuations, _parse_ratio

    assert _parse_ratio("") is None
    assert _parse_ratio("23.51") == 23.51
    assert _parse_ratio("0") is None
    assert _parse_ratio("0", allow_zero=True) == 0
    assert _parse_ratio("-1") is None

    fresh = {
        "2330": {"pe": 23.51, "pb": 8.56, "dy": 0.95, "src": "twse"},
        "8299": {"pe": None, "pb": 3.28, "dy": 1.31, "src": "tpex"},
    }
    prev = {"2330": {"pe": 20}, "8299": {"pe": 9.0, "pb": 1.0, "dy": 2.0}, "0050": {"pe": 12}}

    both_down = {"2330": {"market": "TWSE", "price": 1}, "8299": {"market": "TPEX"}, "0050": {"market": "TWSE"}}
    _apply_valuations(both_down, fresh, prev, False, False)
    assert both_down["2330"]["pe"] == 20 and both_down["2330"]["price"] == 1
    assert both_down["8299"]["pe"] == 9.0
    assert both_down["0050"]["pe"] == 12

    twse_only = {"2330": {"market": "TWSE"}, "8299": {"market": "TPEX"}, "0050": {"market": "TWSE"}}
    _apply_valuations(twse_only, fresh, prev, True, False)
    assert twse_only["2330"]["pe"] == 23.51
    assert twse_only["8299"]["pe"] == 9.0
    assert twse_only["0050"]["pe"] is None

    tpex_only = {"8299": {"market": "TPEX"}}
    _apply_valuations(tpex_only, fresh, prev, False, True)
    assert tpex_only["8299"]["pe"] is None
    assert tpex_only["8299"]["pb"] == 3.28


def test_market_scan_breakout_and_guard():
    from datetime import datetime, timezone, timedelta
    import scan_market as sm

    snap = {
        "2330": {"name": "台積電", "market": "TWSE", "close": 100, "volume": 2_000_000, "pct1": 1.2, "asOfDate": "2026-12-03"},
        "2303": {"name": "聯電", "market": "TWSE", "close": 50, "volume": 3_000_000, "pct1": 3.0, "asOfDate": "2026-12-03"},
        "2454": {"name": "聯發科", "market": "TWSE", "close": 80, "volume": 2_000_000, "pct1": 7.0, "asOfDate": "2026-12-03"},
        "2317": {"name": "鴻海", "market": "TWSE", "close": 10, "volume": 1000, "pct1": 1.0, "asOfDate": "2026-12-03"},
        "3037": {"name": "欣興", "market": "TWSE", "close": 40, "volume": 4_000_000, "pct1": 2.0, "asOfDate": "2026-12-03"},
        "6669": {"name": "緯穎", "market": "TWSE", "close": 40, "volume": 4_000_000, "pct1": 2.0, "asOfDate": "2026-12-03"},
        "3711": {"name": "日月光投控", "market": "TWSE", "close": 40, "volume": 4_000_000, "pct1": None, "asOfDate": "2026-12-03"},
        "2408": {"name": "南亞科", "market": "TWSE", "close": 40, "volume": 4_000_000, "pct1": 6.9, "asOfDate": "2026-12-03"},
    }
    assert sm.select_breakout_candidates(snap, {"2330"}) == ["2303", "3037", "6669", "2408"]

    good = build_pattern()
    good[-1]["d"] = "2026-12-03"
    chase = build_pattern()
    chase[-1] = bar(chase[-2]["c"] * 1.09, 3_200_000)
    chase[-1]["d"] = "2026-12-03"

    def fetch(code, _today):
        if code == "2303":
            raise RuntimeError("yahoo down")
        if code == "3037":
            return None
        if code == "2408":
            return chase
        if code == "6669":
            return good
        raise AssertionError(code)

    found = sm.collect_breakout_movers(["2303", "3037", "6669", "2408"], snap, fetch)
    assert [m["code"] for m in found] == ["6669"]
    assert found[0]["signals"] == ["整理突破"]
    assert found[0]["name"] == "緯穎"

    movers = [
        {"code": "6190", "name": "萬泰科", "signals": ["大漲/接近漲停"], "pct1": 10},
        {"code": "6669", "name": "緯穎", "signals": ["創35日新高"], "pct1": 2},
    ]
    sm.merge_breakout_movers(movers, found)
    assert movers[0]["signals"] == ["大漲/接近漲停"]
    assert movers[1]["signals"] == ["創35日新高", "整理突破"]
    sm.merge_breakout_movers(movers, found)
    assert movers[1]["signals"].count("整理突破") == 1
    assert len(movers) == 2

    fresh = sm.collect_breakout_movers(["2409"], {
        "2409": {"name": "新股", "market": "TPEX", "close": 20, "volume": 6_000_000, "pct1": 1, "asOfDate": "2026-12-03"},
    }, lambda code, today: good)
    sm.merge_breakout_movers(movers, fresh)
    assert [m["code"] for m in movers] == ["6190", "6669", "2409"]
    assert movers[2]["signals"] == ["整理突破"]

    stale = [dict(item) for item in good]
    stale[-1]["d"] = "2026-12-02"
    assert sm.collect_breakout_movers(["6669"], snap, lambda code, today: stale) == []

    tz = timezone(timedelta(hours=8))
    afternoon = datetime(2026, 12, 4, 14, 45, tzinfo=tz)
    morning = datetime(2026, 12, 4, 10, 30, tzinfo=tz)
    late = datetime(2026, 12, 4, 17, 30, tzinfo=tz)
    mismatch = {"twseDate": "2026-12-04", "tpexDate": "2026-12-03", "date": "TWSE 2026-12-04／TPEX 2026-12-03"}
    aligned = {"twseDate": "2026-12-04", "tpexDate": "2026-12-04", "date": "2026-12-04"}
    prev = {"date": "2026-12-03"}
    assert sm.scan_covers_latest_session(mismatch, afternoon) is False
    assert sm.scan_covers_latest_session(aligned, afternoon) is True
    assert sm.scan_covers_latest_session(prev, morning) is True
    assert sm.scan_covers_latest_session(prev, afternoon) is False
    assert sm.should_skip_scheduled_scan("workflow_dispatch", aligned, afternoon, 5) is False
    assert sm.should_skip_scheduled_scan("schedule", aligned, afternoon, 0) is True
    assert sm.should_skip_scheduled_scan("schedule", mismatch, afternoon, 1) is True
    assert sm.should_skip_scheduled_scan("schedule", mismatch, datetime(2026, 12, 4, 14, 0, tzinfo=tz), 0) is False
    assert sm.should_skip_scheduled_scan("schedule", mismatch, late, 3) is False
    assert sm.should_skip_scheduled_scan("schedule", aligned, late, 3) is True


def test_simplify_tier_and_inbox_flags():
    # 緩步上漲，讓 EMA20 在 EMA60 之上，收盤也在 EMA20 之上。
    closes = [100.0]
    for _ in range(79):
        closes.append(round(closes[-1] * 1.004, 4))
    highs = [c * 1.01 for c in closes]
    lows = [c * 0.99 for c in closes]
    volumes = [1_000_000.0] * len(closes)
    e20 = ema_series(closes, 20)
    e60 = ema_series(closes, 60)
    atr = wilder_atr(highs, lows, closes, 14)
    tier, line = simplify_tier(closes, e20, e60, atr)
    assert tier == "2X", tier
    assert line == e60[-1] - 0.75 * atr[-1]

    # 最後一根收到 EMA20 之下，但還高於出場價，維持 1X。
    pulled = closes[:]
    pulled[-1] = e20[-1] * 0.99
    assert pulled[-1] > e60[-1] - 0.75 * atr[-1]
    tier, _line = simplify_tier(pulled, ema_series(pulled, 20), ema_series(pulled, 60), wilder_atr([c * 1.005 for c in pulled], [c * 0.995 for c in pulled], pulled, 14))
    assert tier == "1X", tier

    # 連續兩根收在出場價之下才是 0；只跌破一根仍是 1X。
    crashed = closes[:]
    crashed[-1] = 1.0
    one = simplify_tier(crashed, ema_series(crashed, 20), ema_series(crashed, 60), wilder_atr(highs, lows, crashed, 14))[0]
    assert one == "1X", one
    crashed[-2] = 1.0
    two = simplify_tier(crashed, ema_series(crashed, 20), ema_series(crashed, 60), wilder_atr(highs, [0.5] * len(crashed), crashed, 14))[0]
    assert two == "0", two

    flags = inbox_bar_flags(highs, lows, closes, volumes)
    assert flags["tier"] == "2X"
    assert flags["volSpike"] is False
    spiked = volumes[:]
    spiked[-1] = 2_500_000
    assert inbox_bar_flags(highs, lows, closes, spiked)["volSpike"] is True
    breakout_closes = closes[:]
    breakout_highs = highs[:]
    breakout_closes[-1] = max(highs[-21:-1]) + 1
    breakout_highs[-1] = breakout_closes[-1]
    assert inbox_bar_flags(breakout_highs, lows, breakout_closes, volumes)["newHigh20"] is True
    flat_highs = highs[:]
    flat_closes = closes[:]
    flat_closes[-1] = max(flat_highs[-21:-1])
    flat_highs[-1] = flat_closes[-1]
    assert inbox_bar_flags(flat_highs, lows, flat_closes, volumes)["newHigh20"] is False

    # 約 13 個交易日：EMA60、ATR(14)、52 週新高都還不能算，也不能冒出 NaN。
    short_n = 13
    short_closes = [100.0 + i for i in range(short_n)]
    short_highs = [c * 1.01 for c in short_closes]
    short_lows = [c * 0.99 for c in short_closes]
    short_vols = [1_000_000.0] * short_n
    short = inbox_bar_flags(short_highs, short_lows, short_closes, short_vols)
    assert short["ema20"] is None and short["ema60"] is None
    assert short["atr14"] is None and short["exitPrice"] is None and short["tier"] is None
    assert short["newHigh20"] is None and short["newHigh52w"] is None and short["volSpike"] is None
    import json
    json.dumps(short, allow_nan=False)


def main():
    test_accepts_clean_pattern()
    test_rejects_chase()
    test_rejects_thin_volume()
    test_rejects_no_break()
    test_percentiles()
    test_valuations_keep_previous_when_source_fails()
    test_market_scan_breakout_and_guard()
    test_simplify_tier_and_inbox_flags()
    print("tech_rules tests ok")


if __name__ == "__main__":
    main()
