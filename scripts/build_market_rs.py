"""抓全市場（market_history 裡的 4 碼個股）近一年日線，做成 3 個月／6 個月報酬分布。

產出 market_rs.json：已排序的報酬陣列，給 fetch_quotes.py 算 RS 百分位（1–99）。
不需要 FinMind 或 GitHub Token。Yahoo Finance chart API 免金鑰。

  python scripts/build_market_rs.py

既有 market_history.json 只有約 40 個交易日，算不了 3 個月（約 63 日）或 6 個月（約 126 日），
所以 RS 母體要另外抓。失敗時不會覆蓋舊的 market_rs.json。
"""
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "market_history.json"
OUTPUT = ROOT / "market_rs.json"
CACHE = ROOT / "scripts" / "backtest" / ".cache" / "rs_partial.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
WORKERS = 8
MIN_NAMES = 800  # 少於這個數就不要覆蓋正式檔，避免半套分布
RET3 = 63
RET6 = 126


def load_codes():
    if not HISTORY.exists():
        print("找不到 market_history.json，無法取得全市場代號", file=sys.stderr)
        return []
    hist = json.loads(HISTORY.read_text(encoding="utf-8"))
    if not hist:
        return []
    latest = sorted(hist)[-1]
    codes = []
    for code in hist[latest]:
        if len(code) == 4 and code.isdigit() and not code.startswith("00"):
            codes.append(code)
    return sorted(set(codes))


def fetch_returns(code):
    opener = urllib.request.build_opener()
    opener.addheaders = [("User-Agent", UA)]
    tz8 = timezone(timedelta(hours=8))
    for suffix in (".TW", ".TWO"):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}?interval=1d&range=1y"
        try:
            with opener.open(url, timeout=20) as res:
                result = (json.loads(res.read().decode("utf-8")).get("chart") or {}).get("result") or []
        except Exception:
            continue
        if not result:
            continue
        chart = result[0]
        quote = ((chart.get("indicators") or {}).get("quote") or [{}])[0]
        closes = [c for c in (quote.get("close") or []) if c and c > 0]
        ts = chart.get("timestamp") or []
        if len(closes) <= RET3:
            continue
        as_of = None
        if ts:
            as_of = datetime.fromtimestamp(ts[-1], tz=tz8).strftime("%Y-%m-%d")
        ret3 = round((closes[-1] / closes[-1 - RET3] - 1) * 100, 2)
        ret6 = round((closes[-1] / closes[-1 - RET6] - 1) * 100, 2) if len(closes) > RET6 else None
        return {"code": code, "ret3m": ret3, "ret6m": ret6, "asOf": as_of}
    return None


def main():
    codes = load_codes()
    if not codes:
        sys.exit(1)
    done = {}
    if CACHE.exists():
        try:
            done = json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            done = {}
    pending = [c for c in codes if c not in done]
    print(f"RS universe {len(codes)} codes, cached {len(done)}, to fetch {len(pending)}")
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    ok = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(fetch_returns, c): c for c in pending}
        for i, fut in enumerate(as_completed(futures), 1):
            code = futures[fut]
            try:
                row = fut.result()
            except Exception:
                row = None
            done[code] = row
            if row:
                ok += 1
            if i % 100 == 0:
                CACHE.write_text(json.dumps(done), encoding="utf-8")
                print(f"  {i}/{len(pending)} ok_batch~{ok}")
            if i % 40 == 0:
                time.sleep(0.2)
    CACHE.write_text(json.dumps(done), encoding="utf-8")
    rows = [v for v in done.values() if v and v.get("ret3m") is not None]
    if len(rows) < MIN_NAMES:
        print(f"只拿到 {len(rows)} 檔 3 個月報酬（門檻 {MIN_NAMES}），不覆蓋 market_rs.json", file=sys.stderr)
        sys.exit(2)
    as_of = max((r.get("asOf") or "") for r in rows)
    payload = {
        "asOf": as_of,
        "source": "yahoo-chart-1y",
        "universe": "market_history 4-digit TWSE/TPEX",
        "n3": len(rows),
        "n6": sum(1 for r in rows if r.get("ret6m") is not None),
        "ret3m": sorted(r["ret3m"] for r in rows),
        "ret6m": sorted(r["ret6m"] for r in rows if r.get("ret6m") is not None),
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"wrote {OUTPUT.name} n3={payload['n3']} n6={payload['n6']} asOf={as_of}")


if __name__ == "__main__":
    main()
