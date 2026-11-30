// 依「大盤體溫」（強勢/震盪/弱勢）分組，回測 FDC 各策略清單的未來報酬。
// 清單規則照抄 views.js renderStrategy；量能＝5日均量/20日均量，成交金額＝收盤×成交量/1e8（億）。
// 清單不做前 N 名截斷，量的是規則本身。質優動能需要歷史 PER/EPS/營收，無資料不測。
// node regime.js <FDC root> <prices_v.json>
const fs = require("fs"), vm = require("vm"), path = require("path");
const [root, pricesPath] = process.argv.slice(2);
const dataSrc = fs.readFileSync(path.join(root, "assets/data.js"), "utf8").replace(/^﻿/, "");
const core = fs.readFileSync(path.join(root, "assets/core.js"), "utf8");
const slice = (a, b) => core.slice(core.indexOf(a), core.indexOf(b));
const ctx = {}; vm.createContext(ctx);
vm.runInContext(dataSrc.replace(/\bconst (\w+)\s*=/g, "var $1 =") + "\n" +
  slice("const MAIL_SCORE_DEFAULTS", "function loadMailScoreParams").replace("const MAIL_SCORE_DEFAULTS", "var MAIL_SCORE_DEFAULTS") +
  slice("function mailPct(v)", "function mailScoreAvg(arr)"), ctx);
const { SECTORS } = ctx;
const P = { ...ctx.MAIL_SCORE_DEFAULTS };

const prices = JSON.parse(fs.readFileSync(pricesPath, "utf8"));
const cal = prices["0050"].d;
const calIdx = {}; cal.forEach((d, i) => { calIdx[d] = i; });
const S = {};
for (const [code, p] of Object.entries(prices)) {
  const idx = {}; p.d.forEach((d, i) => { idx[d] = i; });
  S[code] = { idx, c: p.c, a: p.a, v: p.v };
}
const median = a => { const v = a.filter(x => x != null && !isNaN(x)).sort((x, y) => x - y); if (!v.length) return null; const m = v.length >> 1; return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2; };
const mean = a => a.length ? a.reduce((p, q) => p + q, 0) / a.length : NaN;

// 第 t 天的個股快照（跟 fetch_quotes.parse_chart 同定義）
function snap(code, date) {
  const s = S[code]; if (!s) return null;
  const i = s.idx[date]; if (i == null || i < 20) return null;
  const c = s.c, v = s.v;
  const price = c[i];
  const vol5 = mean(v.slice(i - 4, i + 1)), vol20 = mean(v.slice(i - 19, i + 1));
  return {
    code, price,
    pct1: (price / c[i - 1] - 1) * 100, pct5: (price / c[i - 5] - 1) * 100, pct10: (price / c[i - 10] - 1) * 100,
    close5Ref: c[i - 5], close10Ref: c[i - 10],
    volTrend: vol20 > 0 ? vol5 / vol20 : null,
    amount: price * v[i] / 1e8
  };
}
function fwd(code, date, h) {
  const s = S[code]; if (!s) return null;
  const i = s.idx[date]; if (i == null || i + h >= s.a.length) return null;
  // 確認 i+h 對應的是主日曆往後第 h 個交易日（避免停牌造成錯位）
  const t = calIdx[date]; if (t + h >= cal.length) return null;
  const j = s.idx[cal[t + h]]; if (j == null) return null;
  return (s.a[j] / s.a[i] - 1) * 100;
}

const HS = [5, 10];
const STRATS = ["收件匣前5(Q評分)", "推薦族群(全部成分股)", "精選個股", "TV觀察", "起漲候選", "拉回承接", "族群輪動", "翻轉觀察(族群成分股)", "全股池平均"];
const acc = {}; // acc[regime][strat][h] = [{ret, ex}]
const regimeDays = {};
const rankHist = {}; let prevRanks = {};

for (let t = 25; t < cal.length; t++) {
  const date = cal[t];
  const data = {};
  for (const code of Object.keys(S)) { if (code === "0050") continue; const x = snap(code, date); if (x) data[code] = x; }
  const market = snap("0050", date); if (!market) continue;
  // 族群統計（calcSectorStats）
  const stats = {};
  for (const [sec, list] of Object.entries(SECTORS)) {
    const valid = list.filter(s => data[s.code]);
    if (!valid.length) continue;
    const g = k => median(valid.map(s => data[s.code][k]));
    const up5 = valid.filter(s => data[s.code].pct5 > 0).length;
    stats[sec] = { pct1: g("pct1"), pct5: g("pct5"), pct10: g("pct10"), vsMarket10: g("pct10") - market.pct10, volTrend: +(g("volTrend") || 1).toFixed(3), breadth5: up5 / valid.length, count: valid.length };
  }
  const validStats = Object.entries(stats);
  const beat = validStats.filter(([, s]) => s.vsMarket10 > 0).length;
  let regime = beat >= 13 ? "強勢" : beat >= 8 ? "震盪" : "弱勢";
  if (process.env.REGIME === "trend") {
    // 大盤方向：0050 收盤 vs 20日/60日均線
    const s0 = S["0050"], i0 = s0.idx[date];
    if (i0 < 60) continue;
    const ma = n => mean(s0.c.slice(i0 - n + 1, i0 + 1));
    const px = s0.c[i0], m20 = ma(20), m60 = ma(60);
    regime = px > m60 && m20 > m60 ? "強勢" : px < m60 && m20 < m60 ? "弱勢" : "震盪";
  }

  const members = sec => SECTORS[sec].filter(s => data[s.code]).map(s => data[s.code]);
  const uniq = arr => [...new Map(arr.map(x => [x.code, x])).values()];
  const allStocks = uniq(Object.values(SECTORS).flat().filter(s => data[s.code]).map(s => data[s.code]));

  const longs = validStats.filter(([, s]) => s.count >= 3 && s.breadth5 >= 0.5 && s.vsMarket10 > 2 && s.pct5 > 0 && s.volTrend >= 1.1).sort((a, b) => b[1].vsMarket10 - a[1].vsMarket10);
  const reversals = validStats.filter(([, s]) => s.count >= 3 && s.pct10 < -5 && s.pct1 > 0);
  const top = [];
  longs.slice(0, 3).forEach(([sec]) => members(sec).filter(s => s.pct5 > 0 && s.amount >= 1).sort((a, b) => b.pct10 - a.pct10).slice(0, 3).forEach(s => top.push(s)));
  const tv = allStocks.filter(d => d.pct10 >= 3 && d.pct5 >= 0 && d.pct1 >= -2 && d.pct1 < 7 && d.amount >= 1 && (d.volTrend || 0) >= 1.0);
  const breakouts = allStocks.filter(s => s.pct10 < 6 && s.pct5 > 0 && s.pct1 >= -1 && (s.volTrend ?? 0) >= 1.1 && s.amount >= 0.5);
  const pullbacks = allStocks.filter(s => s.pct10 >= 5 && s.pct5 >= -4 && s.pct5 <= 1 && s.pct1 >= -0.5 && (s.volTrend ?? 99) < 1.0 && s.amount >= 1);
  const rotSecs = validStats.filter(([, s]) => s.vsMarket10 < 0 && s.pct5 > 1 && s.volTrend >= 1.15);
  const rot = [];
  rotSecs.forEach(([sec]) => members(sec).filter(s => s.pct5 > 0 && s.amount >= 1).sort((a, b) => b.pct5 - a.pct5).slice(0, 3).forEach(s => rot.push(s)));

  // 收件匣：追蹤股池 10 日漲幅前 20 → Q 評分前 5
  const top20 = [...allStocks].sort((a, b) => b.pct10 - a.pct10).slice(0, 20);
  const ranks = {}; top20.forEach((s, i) => { ranks[s.code] = i + 1; }); rankHist[date] = ranks;
  const ma = ctx.computeRankMovingAverages(top20, rankHist, date, P.rankMaDays);
  const scored = ctx.computeWeightedScores(top20, prevRanks, P, 20, ma); prevRanks = ranks;
  const inbox = scored.filter(s => !s.isEliminated && !s.incomplete).sort((a, b) => b.total - a.total).slice(0, 5);

  const lists = {
    "收件匣前5(Q評分)": inbox, "推薦族群(全部成分股)": uniq(longs.flatMap(([sec]) => members(sec))), "精選個股": uniq(top), "TV觀察": tv,
    "起漲候選": breakouts, "拉回承接": pullbacks, "族群輪動": uniq(rot), "翻轉觀察(族群成分股)": uniq(reversals.flatMap(([sec]) => members(sec))), "全股池平均": allStocks
  };
  (regimeDays[regime] ||= 0); regimeDays[regime]++;
  for (const h of HS) {
    const b = fwd("0050", date, h); if (b == null) continue;
    for (const [name, list] of Object.entries(lists)) {
      const r = list.map(s => fwd(s.code, date, h)).filter(x => x != null);
      if (!r.length) continue;
      const m = mean(r);
      ((acc[regime] ||= {})[name] ||= {})[h] ||= [];
      acc[regime][name][h].push({ ret: m, ex: m - b, n: r.length });
    }
  }
}

const f = (v, d = 2) => isNaN(v) ? "-" : (v >= 0 ? "+" : "") + v.toFixed(d);
const out = { regimeDays, table: {} };
for (const regime of ["強勢", "震盪", "弱勢"]) {
  console.log(`\n=== ${regime}（${regimeDays[regime] || 0} 天）===`);
  console.log(["策略", "出現天數", "平均檔數", "5日報酬", "5日超額vs0050", "5日勝率", "10日報酬", "10日超額", "10日勝率"].join("\t"));
  for (const name of STRATS) {
    const a5 = acc[regime]?.[name]?.[5] || [], a10 = acc[regime]?.[name]?.[10] || [];
    if (!a5.length) { console.log(`${name}\t0`); continue; }
    const row = [name, a5.length, mean(a5.map(x => x.n)).toFixed(1), f(mean(a5.map(x => x.ret))), f(mean(a5.map(x => x.ex))), (a5.filter(x => x.ex > 0).length / a5.length * 100).toFixed(0) + "%",
      f(mean(a10.map(x => x.ret))), f(mean(a10.map(x => x.ex))), a10.length ? (a10.filter(x => x.ex > 0).length / a10.length * 100).toFixed(0) + "%" : "-"];
    console.log(row.join("\t"));
  }
}
