"""抓 FDC 股池 337 檔 + 0050 近 2 年日線（Yahoo），存 prices.json：{code: {"d":[...], "c":[...], "a":[...]}}"""
import json, re, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(sys.argv[1])
OUT = Path(sys.argv[2])
text = (ROOT / "assets" / "data.js").read_text(encoding="utf-8")
sectors_part = text[: text.index("const STOCK_NAMES")]
codes = sorted(set(re.findall(r'\{code:"(\d{4,6})"', sectors_part)) | {"0050"})
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
op = urllib.request.build_opener(); op.addheaders = [("User-Agent", UA)]
tz8 = timezone(timedelta(hours=8))
out = json.loads(OUT.read_text()) if OUT.exists() else {}

def get(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=2y&events=div,split"
    try:
        with op.open(url, timeout=20) as r:
            res = json.loads(r.read())["chart"]["result"]
        return res[0] if res else None
    except Exception:
        return None

for i, code in enumerate(codes):
    if code in out: continue
    ch = get(f"{code}.TW") or get(f"{code}.TWO")
    if not ch or not ch.get("timestamp"):
        print("fail", code, file=sys.stderr); continue
    q = ch["indicators"]["quote"][0]; adj = (ch["indicators"].get("adjclose") or [{}])[0].get("adjclose") or q["close"]
    d, c, a, v = [], [], [], []
    for ts, cl, ac, vo in zip(ch["timestamp"], q["close"], adj, q.get("volume") or [0]*len(adj)):
        if cl is None or cl <= 0 or ac is None: continue
        v.append(vo or 0)
        d.append(datetime.fromtimestamp(ts, tz=tz8).strftime("%Y-%m-%d")); c.append(round(cl, 4)); a.append(round(ac, 4))
    out[code] = {"d": d, "c": c, "a": a, "v": v}
    if i % 40 == 0:
        OUT.write_text(json.dumps(out)); print(i, code, len(d))
    time.sleep(0.1)
OUT.write_text(json.dumps(out))
print("done", len(out), "of", len(codes))
