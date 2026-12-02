"""整理突破規則的合成資料測試。不連網。

  python scripts/test_tech_rules.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tech_rules import (  # noqa: E402
    BREAKOUT,
    evaluate_breakout,
    percentile_against,
    percentile_ranks,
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


def main():
    test_accepts_clean_pattern()
    test_rejects_chase()
    test_rejects_thin_volume()
    test_rejects_no_break()
    test_percentiles()
    print("tech_rules tests ok")


if __name__ == "__main__":
    main()
