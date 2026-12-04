"""
從 Yahoo Finance 公開的 chart API 抓取台股目前報價（約 15 分鐘延遲），
寫成 quotes.json 給前端讀取（透過 raw.githubusercontent.com，繞過瀏覽器 CORS 限制）。

原本改抓證交所 MIS API，但該 API 會擋掉雲端機房（GitHub Actions/Azure 等）的 IP，
在 Actions 上一律回 502，因此換成 Yahoo Finance（不擋雲端 IP，且免登入免金鑰）。

另外從 wantgoo.com 抓取台灣 VIX（臺指選擇權波動率指數），存入 vixtwn 欄位。
TAIFEX/mis.taifex.com.tw 頁面全為 JS 動態載入，無公開 REST API，
wantgoo.com 的 /index/vixtwn 為 server-rendered HTML，可直接用 regex 解析。

本益比、股價淨值比、殖利率來自證交所與櫃買的公開 OpenAPI，寫進每檔的 pe / pb / dy。
任一端失敗就保留 quotes.json 裡上一筆，不中斷報價更新。空字串（虧損公司）寫成 null。
"""
import json
import re
import sys
import time
import urllib.request
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from tech_rules import enrich_last, evaluate_breakout, percentile_against, percentile_ranks  # noqa: E402

DATA_JS = ROOT / "assets" / "data.js"
INDEX_HTML = ROOT / "index.html"
OUTPUT = ROOT / "quotes.json"
BREAKOUT_LOG = ROOT / "breakout_log.json"
MARKET_RS = ROOT / "market_rs.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
# range=2y：同一支請求同時算出 5/10 日漲跌、60 日新高、52 週新高、EMA20/60、
# 3 個月與 6 個月報酬，以及整理突破。每檔仍然只打一次。
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1d&range=2y"
TWSE_VAL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
TPEX_VAL_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis"


def extract_codes():
    src = DATA_JS if DATA_JS.exists() else INDEX_HTML
    text = src.read_text(encoding="utf-8")
    codes = set(re.findall(r'\{code:"(\d{4,6}[A-Z]?)"', text))
    if not codes and src != INDEX_HTML and INDEX_HTML.exists():
        codes = set(re.findall(r'\{code:"(\d{4,6}[A-Z]?)"', INDEX_HTML.read_text(encoding="utf-8")))
    codes.add("0050")  # 大盤基準，前端用來算族群 vs 大盤強弱，沒有寫在 SECTORS 清單裡
    return sorted(codes)


def fetch_chart(opener, symbol):
    url = CHART_URL.format(symbol=symbol)
    try:
        with opener.open(url, timeout=15) as res:
            data = json.loads(res.read().decode("utf-8"))
        result = (data.get("chart") or {}).get("result") or []
        return result[0] if result else None
    except Exception:
        return None


def _fetch_market_chart(opener, code):
    # 不依賴靜態交易所分類表，直接對 Yahoo 嘗試 .TW（上市）再嘗試 .TWO（上櫃）
    chart = fetch_chart(opener, f"{code}.TW")
    if chart:
        return "TWSE", chart
    chart = fetch_chart(opener, f"{code}.TWO")
    if chart:
        return "TPEX", chart
    return None, None


def _extract_aligned_series(chart):
    """從 Yahoo chart 整理出對齊今日報價的序列（由舊到新）。

    每根為 [date, close, volume, high, low]。
    """
    meta = chart.get("meta") or {}
    timestamps = chart.get("timestamp") or []
    quote = ((chart.get("indicators") or {}).get("quote") or [{}])[0]
    raw_closes = quote.get("close") or []
    raw_vols = quote.get("volume") or []
    raw_highs = quote.get("high") or []
    raw_lows = quote.get("low") or []

    tz8 = timezone(timedelta(hours=8))
    bars = []
    for i, c in enumerate(raw_closes):
        if c is None or c <= 0:
            continue
        ts = timestamps[i] if i < len(timestamps) else None
        v = raw_vols[i] if i < len(raw_vols) else None
        h = raw_highs[i] if i < len(raw_highs) else None
        lo = raw_lows[i] if i < len(raw_lows) else None
        d_str = datetime.fromtimestamp(ts, tz=tz8).strftime("%Y-%m-%d") if ts else None
        close = float(c)
        bars.append([
            d_str,
            close,
            float(v) if (v is not None and v >= 0) else 0.0,
            float(h) if (h is not None and h > 0) else close,
            float(lo) if (lo is not None and lo > 0) else close,
        ])

    reg_price = meta.get("regularMarketPrice")
    reg_vol = meta.get("regularMarketVolume")
    reg_time = meta.get("regularMarketTime")
    if reg_price is not None and reg_price > 0:
        reg_date = datetime.fromtimestamp(reg_time, tz=tz8).strftime("%Y-%m-%d") if reg_time else None
        if bars and reg_date and bars[-1][0] == reg_date:
            bars[-1][1] = float(reg_price)
            if reg_vol is not None and reg_vol >= 0:
                bars[-1][2] = float(reg_vol)
            bars[-1][3] = max(bars[-1][3], float(reg_price))
            bars[-1][4] = min(bars[-1][4], float(reg_price))
        elif not bars or (reg_date and bars[-1][0] != reg_date):
            px = float(reg_price)
            bars.append([reg_date, px, float(reg_vol) if (reg_vol is not None and reg_vol >= 0) else 0.0, px, px])

    return bars


def _chart_looks_stale(chart):
    """偵測 Yahoo meta 的 regularMarketPrice 卡在昨收、卻帶非零 regularMarketChangePercent 的矛盾狀態。"""
    meta = chart.get("meta") or {}
    price = meta.get("regularMarketPrice")
    yahoo_pct = meta.get("regularMarketChangePercent")
    bars = _extract_aligned_series(chart)
    prev_close = bars[-2][1] if len(bars) >= 2 else meta.get("previousClose")
    if price is None or prev_close is None or yahoo_pct is None:
        return False
    return abs(price - prev_close) < 1e-6 and abs(yahoo_pct) > 0.05


def fetch_one(opener, code):
    market, chart = _fetch_market_chart(opener, code)
    if chart is None:
        print(f"fetch failed for {code}", file=sys.stderr)
        return None, None
    for _ in range(2):
        if not _chart_looks_stale(chart):
            break
        time.sleep(3)
        retry_market, retry_chart = _fetch_market_chart(opener, code)
        if retry_chart is None:
            break
        market, chart = retry_market, retry_chart
    else:
        print(f"warning: {code} regularMarketPrice looks stale after retries", file=sys.stderr)
    return market, chart


def parse_chart(code, market, chart):
    if not chart:
        return None

    meta = chart.get("meta") or {}
    bars = _extract_aligned_series(chart)
    if not bars:
        price = meta.get("regularMarketPrice")
        if price is None:
            return None
        return {"market": market, "price": round(float(price), 2), "pct1": None, "amount": None}

    closes = [b[1] for b in bars]
    volumes = [b[2] for b in bars]
    price = closes[-1]
    volume = meta.get("regularMarketVolume")
    if volume is None:
        volume = volumes[-1]

    prev_close = closes[-2] if len(closes) >= 2 else meta.get("previousClose")
    pct1 = round((price - prev_close) / prev_close * 100, 2) if prev_close else None

    close5_ref = closes[-6] if len(closes) >= 6 else None
    close10_ref = closes[-11] if len(closes) >= 11 else None
    pct5 = round((price - close5_ref) / close5_ref * 100, 2) if close5_ref else None
    pct10 = round((price - close10_ref) / close10_ref * 100, 2) if close10_ref else None

    # 量能趨勢：近 5 日均量 / 近 20 日均量（與系統指標說明一致）
    # 若目前為台股盤中（09:00-13:30）且今日累積量尚未超過前 5 日均量，改用最近 5 個完整交易日，
    # 避免早盤剛開盤時因累積量偏小而誤判成「量縮／資金流出」。
    tz8 = timezone(timedelta(hours=8))
    now_tpe = datetime.now(tz=tz8)
    is_intraday = (now_tpe.weekday() < 5) and (900 <= now_tpe.hour * 100 + now_tpe.minute < 1330)
    vol_window = volumes[:-1] if (is_intraday and len(volumes) >= 21 and volumes[-1] < (sum(volumes[-6:-1]) / 5)) else volumes
    vol_trend = None
    if len(vol_window) >= 20:
        vol5 = sum(vol_window[-5:]) / 5
        vol20 = sum(vol_window[-20:]) / 20
        if vol20 > 0:
            vol_trend = round(vol5 / vol20, 3)
    elif len(vol_window) >= 10:
        vol5 = sum(vol_window[-5:]) / 5
        vol5p = sum(vol_window[-10:-5]) / 5
        if vol5p > 0:
            vol_trend = round(vol5 / vol5p, 3)

    prior_closes = closes[:-1][-60:]
    prior_high = round(max(prior_closes), 2) if prior_closes else None
    new_high_days = len(prior_closes)
    new_high = bool(prior_high is not None and price > prior_high)

    amount = round(price * volume / 1e8, 2) if volume else None

    tech_bars = [
        {"c": b[1], "v": b[2], "h": b[3] if len(b) > 3 else b[1], "l": b[4] if len(b) > 4 else b[1]}
        for b in bars
    ]
    # 盤中量能還沒放大時，1.5 倍門檻自然不會過，不會把早盤半套成交量算成突破。
    enriched = enrich_last(tech_bars)
    brk = evaluate_breakout(tech_bars) if len(tech_bars) >= 80 else None

    return {
        "market": market,
        "price": round(price, 2),
        "pct1": pct1,
        "pct5": pct5,
        "pct10": pct10,
        "amount": amount,
        "volTrend": vol_trend,
        "close5Ref": round(close5_ref, 2) if close5_ref else None,
        "close10Ref": round(close10_ref, 2) if close10_ref else None,
        "priorHigh": prior_high,
        "newHigh": new_high,
        "newHighDays": new_high_days,
        "asOfDate": bars[-1][0],
        "ema20": enriched.get("ema20"),
        "ema60": enriched.get("ema60"),
        "ema60Up": enriched.get("ema60Up"),
        "distEma20": enriched.get("distEma20"),
        "ret3m": enriched.get("ret3m"),
        "ret6m": enriched.get("ret6m"),
        "high52w": enriched.get("high52w"),
        "newHigh52w": enriched.get("newHigh52w"),
        "brk": brk,
    }


def fetch_vixtwn(opener):
    """從 TAIFEX getVixData 抓台灣 VIX 分時資料（官方端點，不需登入，不擋雲端 IP）。"""
    tz8 = timezone(timedelta(hours=8))
    today = datetime.now(tz=tz8)

    def parse_vix_file(content):
        """解析 tab-separated VIX 檔，只取時間欄為純數字的列，回傳最後一筆 (price, time_str)。
        TAIFEX 盤中不發布當日檔（返回 HTML），收盤後才有。"""
        if content.lstrip().startswith("<"):  # HTML 錯誤頁，非資料
            return None, None
        last_price, last_time = None, None
        for line in content.split("\n"):
            parts = line.strip().split("\t")
            if len(parts) < 5:
                continue
            time_col = parts[1].strip()
            if not time_col.isdigit():  # 跳過 "Last 1 min AVG" 等非時間列
                continue
            try:
                price = float(parts[-1].strip())
                if price > 0:
                    last_price = price
                    last_time = time_col
            except ValueError:
                pass
        return last_price, last_time

    # 嘗試最近 5 個自然日（跳假日、盤中當日檔未發布等情況）
    for offset in range(5):
        d = today - timedelta(days=offset)
        ds = d.strftime("%Y%m%d")
        url = f"https://www.taifex.com.tw/cht/7/getVixData?filesname={ds}"
        try:
            with opener.open(url, timeout=12) as r:
                content = r.read().decode("big5", errors="ignore")
            price, raw_time = parse_vix_file(content)
            if not price:
                continue

            # 時間：13450000 → "13:45"
            t = int(raw_time)
            hour, minute = t // 1000000, (t % 1000000) // 10000
            time_str = f"{hour:02d}:{minute:02d}"

            # 抓前一交易日最後收盤，算 pct1
            pct1 = None
            for prev_off in range(1, 6):
                pd = d - timedelta(days=prev_off)
                try:
                    with opener.open(
                        f"https://www.taifex.com.tw/cht/7/getVixData?filesname={pd.strftime('%Y%m%d')}",
                        timeout=8
                    ) as r2:
                        prev_content = r2.read().decode("big5", errors="ignore")
                    prev_price, _ = parse_vix_file(prev_content)
                    if prev_price:
                        pct1 = round((price - prev_price) / prev_price * 100, 2)
                        break
                except Exception:
                    pass

            print(f"fetch_vixtwn: TAIFEX {ds} → {price}")
            return {"price": price, "pct1": pct1, "prev_close": None,
                    "date": d.strftime("%Y-%m-%d"), "time": time_str}
        except Exception as e:
            print(f"fetch_vixtwn: {ds} failed: {e}", file=sys.stderr)

    print("fetch_vixtwn: 所有日期均失敗", file=sys.stderr)
    return None


def fetch_taiex(opener):
    """從 Yahoo 抓加權指數 ^TWII（約 15 分鐘延遲），給前端凱利動態槓桿面板判斷目前檔位，
    並附 20/60 日均線給「大盤體溫」判斷多頭／盤整／空頭（用 6mo 確保有 60 根K棒）。"""
    chart = None
    try:
        with opener.open(CHART_URL.format(symbol="%5ETWII").replace("range=2y", "range=6mo"), timeout=15) as res:
            result = (json.loads(res.read().decode("utf-8")).get("chart") or {}).get("result") or []
            chart = result[0] if result else None
    except Exception:
        chart = None
    if not chart:
        print("fetch_taiex: failed", file=sys.stderr)
        return None
    bars = _extract_aligned_series(chart)
    if not bars:
        return None
    price = bars[-1][1]
    prev = bars[-2][1] if len(bars) >= 2 else None
    closes = [b[1] for b in bars]
    ma = lambda n: round(sum(closes[-n:]) / n, 2) if len(closes) >= n else None
    tz8 = timezone(timedelta(hours=8))
    reg_time = (chart.get("meta") or {}).get("regularMarketTime")
    t_str = datetime.fromtimestamp(reg_time, tz=tz8).strftime("%H:%M") if reg_time else None
    return {
        "price": round(price, 2),
        "pct1": round((price - prev) / prev * 100, 2) if prev else None,
        "date": bars[-1][0],
        "time": t_str,
        "ma20": ma(20),
        "ma60": ma(60),
    }


def _parse_ratio(raw, allow_zero=False):
    """公開 API 的比率是字串。空字串、橫線、無法解析或負值都當成沒有資料。"""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text or text in {"-", "—", "N/A", "n/a", "null", "None", "NaN"}:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    if value != value or value < 0 or (value == 0 and not allow_zero):
        return None
    return round(value, 2)


def _ingest_valuation_rows(rows, src, code_key, pe_key, dy_key, pb_key, fresh):
    n = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        code = str(row.get(code_key) or "").strip()
        if not code:
            continue
        fresh[code] = {
            "pe": _parse_ratio(row.get(pe_key), allow_zero=False),
            "dy": _parse_ratio(row.get(dy_key), allow_zero=True),
            "pb": _parse_ratio(row.get(pb_key), allow_zero=True),
            "src": src,
        }
        n += 1
    return n


def _fetch_valuation_source(opener, url, src, code_key, pe_key, dy_key, pb_key, fresh):
    try:
        with opener.open(url, timeout=25) as res:
            data = json.loads(res.read().decode("utf-8"))
    except Exception as e:
        print(f"valuations {src} failed: {e}", file=sys.stderr)
        return False
    if not isinstance(data, list) or len(data) < 100:
        print(f"valuations {src} unexpected payload", file=sys.stderr)
        return False
    n = _ingest_valuation_rows(data, src, code_key, pe_key, dy_key, pb_key, fresh)
    print(f"valuations {src}: {n} rows")
    return n >= 100


def fetch_valuations(opener):
    """回傳 (code -> {pe, pb, dy, src}, twse_ok, tpex_ok)。失敗的那一端不會清掉舊值。"""
    fresh = {}
    twse_ok = _fetch_valuation_source(
        opener, TWSE_VAL_URL, "twse", "Code", "PEratio", "DividendYield", "PBratio", fresh
    )
    tpex_ok = _fetch_valuation_source(
        opener, TPEX_VAL_URL, "tpex", "SecuritiesCompanyCode", "PriceEarningRatio", "YieldRatio", "PriceBookRatio", fresh
    )
    return fresh, twse_ok, tpex_ok


def _apply_valuations(quotes, fresh, prev, twse_ok, tpex_ok):
    """成功的交易所用新值（含 null）；失敗的交易所沿用 prev。"""
    for code, q in quotes.items():
        market = q.get("market")
        if market == "TPEX":
            src, ok = "tpex", tpex_ok
        elif market == "TWSE":
            src, ok = "twse", twse_ok
        else:
            src, ok = None, twse_ok or tpex_ok
        got = fresh.get(code) if isinstance(fresh, dict) else None
        if ok and got and (src is None or got.get("src") == src):
            q["pe"], q["pb"], q["dy"] = got.get("pe"), got.get("pb"), got.get("dy")
        elif ok:
            q["pe"] = q["pb"] = q["dy"] = None
        else:
            old = prev.get(code) if isinstance(prev, dict) else None
            old = old if isinstance(old, dict) else {}
            q["pe"] = old.get("pe")
            q["pb"] = old.get("pb")
            q["dy"] = old.get("dy")
    return quotes


def _load_prev_quotes():
    if not OUTPUT.exists():
        return {}
    try:
        data = json.loads(OUTPUT.read_text(encoding="utf-8"))
    except Exception:
        return {}
    quotes = data.get("quotes") if isinstance(data, dict) else None
    return quotes if isinstance(quotes, dict) else {}


def _load_market_rs():
    if not MARKET_RS.exists():
        return None
    try:
        data = json.loads(MARKET_RS.read_text(encoding="utf-8"))
    except Exception:
        return None
    if len(data.get("ret3m") or []) < 100 and len(data.get("ret6m") or []) < 100:
        return None
    return data


def _attach_rs(quotes):
    """把 3/6 個月報酬換成 1–99 百分位。有 market_rs.json 就對全市場，否則對本次股池。"""
    market = _load_market_rs()
    ret3 = {c: q.get("ret3m") for c, q in quotes.items() if c != "0050" and q.get("ret3m") is not None}
    ret6 = {c: q.get("ret6m") for c, q in quotes.items() if c != "0050" and q.get("ret6m") is not None}
    if market:
        rs3 = percentile_against(market.get("ret3m") or [], ret3)
        rs6 = percentile_against(market.get("ret6m") or [], ret6)
        scope = "market"
        as_of = market.get("asOf")
        count = market.get("n3") or len(market.get("ret3m") or [])
    else:
        rs3 = percentile_ranks(ret3)
        rs6 = percentile_ranks(ret6)
        scope = "pool"
        as_of = None
        count = len(ret3)
    for code, q in quotes.items():
        if code == "0050":
            continue
        if code in rs3:
            q["rs3"] = rs3[code]
        if code in rs6:
            q["rs6"] = rs6[code]
    return scope, as_of, count


def merge_breakout_log(existing, quotes, now_tpe):
    """把目前 quotes 裡 brk.baseHigh 有值的台股代號追加進紀錄。

    前端「整理突破」只看這個欄位，不另外重算。已有的代號保留第一次的 since，
    不符合的也不刪。回傳 (新文件, 這次新加入的代號)。
    """
    stocks = {}
    if isinstance(existing, dict):
        raw = existing.get("stocks") or {}
        if isinstance(raw, dict):
            for code, rec in raw.items():
                if not isinstance(code, str) or not code.isdigit():
                    continue
                since = rec.get("since") if isinstance(rec, dict) else None
                if since:
                    stocks[code] = {"since": str(since)}
    stamp = now_tpe.strftime("%Y-%m-%d %H:%M")
    added = []
    for code, quote in quotes.items():
        if not str(code).isdigit():
            continue
        brk = quote.get("brk") if isinstance(quote, dict) else None
        if not isinstance(brk, dict) or brk.get("baseHigh") is None:
            continue
        if code in stocks:
            continue
        stocks[code] = {"since": stamp}
        added.append(code)
    kept_updated = existing.get("updated") if isinstance(existing, dict) else None
    doc = {
        "updated": stamp if added or not kept_updated else kept_updated,
        "stocks": dict(sorted(stocks.items())),
    }
    return doc, added


def update_breakout_log(quotes, now_tpe=None):
    """有新代號才覆寫檔案，避免每次報價都產生一次無變化的 commit。"""
    now_tpe = now_tpe or datetime.now(timezone(timedelta(hours=8)))
    existing = {}
    if BREAKOUT_LOG.exists():
        try:
            existing = json.loads(BREAKOUT_LOG.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"breakout_log 讀取失敗，改以空紀錄繼續：{e}", file=sys.stderr)
            existing = {}
    doc, added = merge_breakout_log(existing, quotes, now_tpe)
    if added or not BREAKOUT_LOG.exists():
        BREAKOUT_LOG.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"breakout_log: +{len(added)} total={len(doc['stocks'])}" + (f" new={','.join(added)}" if added else ""))
    return added


def main():
    codes = extract_codes()
    if not codes:
        print("no codes found in index.html", file=sys.stderr)
        sys.exit(1)

    opener = urllib.request.build_opener()
    opener.addheaders = [("User-Agent", UA)]

    quotes = {}
    for code in codes:
        market, chart = fetch_one(opener, code)
        parsed = parse_chart(code, market, chart)
        if parsed:
            quotes[code] = parsed
        time.sleep(0.15)

    vixtwn = fetch_vixtwn(opener)
    if vixtwn:
        print(f"VIXTWN: {vixtwn['price']} ({vixtwn['date']} {vixtwn['time']})")
    else:
        print("VIXTWN: 抓取失敗", file=sys.stderr)

    taiex = fetch_taiex(opener)
    print(f"TAIEX: {taiex['price']} ({taiex['date']} {taiex['time']})" if taiex else "TAIEX: 抓取失敗")

    rs_scope, rs_asof, rs_count = _attach_rs(quotes)
    brk_n = sum(1 for q in quotes.values() if q.get("brk"))
    print(f"RS scope={rs_scope} n={rs_count} asOf={rs_asof} breakouts={brk_n}")

    prev_quotes = _load_prev_quotes()
    fresh_vals, twse_ok, tpex_ok = fetch_valuations(opener)
    _apply_valuations(quotes, fresh_vals, prev_quotes, twse_ok, tpex_ok)
    with_pe = sum(1 for q in quotes.values() if isinstance(q.get("pe"), (int, float)))
    print(f"PE: twse_ok={twse_ok} tpex_ok={tpex_ok} with_pe={with_pe}/{len(quotes)}")

    tz8 = timezone(timedelta(hours=8))
    output = {
        "updated": datetime.now(tz8).strftime("%Y-%m-%d %H:%M:%S"),
        "quotes": quotes,
        "vixtwn": vixtwn,
        "taiex": taiex,
        "rsScope": rs_scope,
        "rsAsOf": rs_asof,
        "rsCount": rs_count,
    }
    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"wrote {len(quotes)} quotes to {OUTPUT}")
    update_breakout_log(quotes, datetime.now(tz8))


if __name__ == "__main__":
    main()
