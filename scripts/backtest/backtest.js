// 用 core.js 原封不動的評分函式，逐日重建收件匣評分，量測評分與未來報酬的關係。
// node backtest.js <FDC root> <prices.json>
const fs = require("fs"), vm = require("vm"), path = require("path");
const [root, pricesPath] = process.argv.slice(2);
const dataSrc = fs.readFileSync(path.join(root, "assets/data.js"), "utf8").replace(/^﻿/, "");
const core = fs.readFileSync(path.join(root, "assets/core.js"), "utf8");
const slice = (a, b) => core.slice(core.indexOf(a), core.indexOf(b));
const scoringSrc =
  slice("const MAIL_SCORE_DEFAULTS", "function loadMailScoreParams") +
  slice("function mailPct(v)", "function mailScoreAvg(arr)");
const ctx = {};
vm.createContext(ctx);
vm.runInContext(dataSrc.replace(/\bconst (\w+)\s*=/g, "var $1 =") + "\n" + scoringSrc.replace(/\bconst (MAIL_SCORE_DEFAULTS)\s*=/, "var $1 ="), ctx);
const params = { ...ctx.MAIL_SCORE_DEFAULTS };

const prices = JSON.parse(fs.readFileSync(pricesPath, "utf8"));
// 以 0050 的交易日為主日曆，各股對齊（缺值＝停牌，當天不列入）
const cal = prices["0050"].d;
const series = {};
for (const [code, p] of Object.entries(prices)) {
  const c = {}, a = {};
  p.d.forEach((d, i) => { c[d] = p.c[i]; a[d] = p.a[i]; });
  series[code] = { c, a };
}
const universe = Object.keys(prices).filter(c => c !== "0050" && ctx.STOCK_NAMES[c]);
const HORIZONS = [1, 3, 5, 10];

const rankHistory = {};
let prevRanks = {};
const rows = []; // 每檔每日一列
for (let t = 10; t < cal.length; t++) {
  const date = cal[t], d5 = cal[t - 5], d10 = cal[t - 10];
  const cands = [];
  for (const code of universe) {
    const s = series[code].c;
    if (s[date] == null || s[d5] == null || s[d10] == null) continue;
    cands.push({ code, price: s[date], pct10: (s[date] / s[d10] - 1) * 100, pct5: (s[date] / s[d5] - 1) * 100, close5Ref: s[d5], close10Ref: s[d10] });
  }
  if (cands.length < 50) continue;
  cands.sort((x, y) => y.pct10 - x.pct10);
  const top20 = cands.slice(0, 20);
  const ranks = {}; top20.forEach((s, i) => { ranks[s.code] = i + 1; });
  rankHistory[date] = ranks;
  const rankMa = ctx.computeRankMovingAverages(top20, rankHistory, date, params.rankMaDays);
  const scored = ctx.computeWeightedScores(top20, prevRanks, params, 20, rankMa);
  prevRanks = ranks;

  // 未來報酬（還原權值收盤，收盤進收盤出）
  const fwd = (code, h) => {
    if (t + h >= cal.length) return null;
    const a = series[code].a, a0 = a[date], a1 = a[cal[t + h]];
    return a0 && a1 ? (a1 / a0 - 1) * 100 : null;
  };
  const uni = {};
  HORIZONS.forEach(h => {
    const v = cands.map(s => fwd(s.code, h)).filter(x => x != null);
    uni[h] = v.length ? v.reduce((p, q) => p + q, 0) / v.length : null;
  });
  const bench = {}; HORIZONS.forEach(h => { bench[h] = fwd("0050", h); });
  scored.forEach(s => {
    const r = { date, code: s.code, rank: s.rank, total: s.total, eliminated: s.isEliminated || s.incomplete, rankScore: s.rankScore, accelScore: s.accelScore, sectorScore: s.sectorScore, pct5: s.pct5, pct10: s.pct10 };
    HORIZONS.forEach(h => { r["f" + h] = fwd(s.code, h); r["u" + h] = uni[h]; r["b" + h] = bench[h]; });
    rows.push(r);
  });
}

// ---------- 統計 ----------
const mean = a => a.length ? a.reduce((p, q) => p + q, 0) / a.length : NaN;
const sd = a => { const m = mean(a); return Math.sqrt(a.reduce((p, q) => p + (q - m) ** 2, 0) / (a.length - 1)); };
const rankArr = a => { const idx = a.map((v, i) => [v, i]).sort((x, y) => x[0] - y[0]); const r = new Array(a.length); let i = 0; while (i < idx.length) { let j = i; while (j + 1 < idx.length && idx[j + 1][0] === idx[i][0]) j++; for (let k = i; k <= j; k++) r[idx[k][1]] = (i + j) / 2; i = j + 1; } return r; };
const pearson = (x, y) => { const mx = mean(x), my = mean(y); let n = 0, dx = 0, dy = 0; x.forEach((v, i) => { n += (v - mx) * (y[i] - my); dx += (v - mx) ** 2; dy += (y[i] - my) ** 2; }); return dx && dy ? n / Math.sqrt(dx * dy) : NaN; };
const spearman = (x, y) => pearson(rankArr(x), rankArr(y));
const byDate = {}; rows.forEach(r => (byDate[r.date] ||= []).push(r));
const dates = Object.keys(byDate).sort();
const fmt = (v, d = 2) => (v == null || isNaN(v) ? "-" : (v >= 0 ? "+" : "") + v.toFixed(d));

const report = { period: [dates[0], dates[dates.length - 1]], days: dates.length, universe: universe.length, horizons: {} };
for (const h of HORIZONS) {
  const k = "f" + h;
  // 1) 每日 IC：在「未淘汰」名單內，評分 vs 未來報酬（Spearman）；另算前20全體（淘汰者 total=0）
  const icQual = [], icAll = [], icPct10 = [], icPct5 = [], icRank = [], icAccel = [], icSector = [];
  const topK = [], restQual = [], elim = [], all20 = [], uniA = [], benchA = [], topKminusAll = [];
  const nonOverlap = []; // 每 h 天取一次，避免重疊報酬膨脹顯著性
  dates.forEach((d, di) => {
    const rs = byDate[d].filter(r => r[k] != null);
    if (rs.length < 10) return;
    const q = rs.filter(r => !r.eliminated);
    if (q.length >= 5) {
      icQual.push(spearman(q.map(r => r.total), q.map(r => r[k])));
      icRank.push(spearman(q.map(r => r.rankScore), q.map(r => r[k])));
      icAccel.push(spearman(q.map(r => r.accelScore), q.map(r => r[k])));
      icSector.push(spearman(q.map(r => r.sectorScore), q.map(r => r[k])));
    }
    icAll.push(spearman(rs.map(r => r.total), rs.map(r => r[k])));
    icPct10.push(spearman(rs.map(r => r.pct10), rs.map(r => r[k])));
    icPct5.push(spearman(rs.map(r => r.pct5), rs.map(r => r[k])));
    const sorted = [...q].sort((a, b) => b.total - a.total);
    const tk = sorted.slice(0, params.backtestTopK), rest = sorted.slice(params.backtestTopK);
    const e = rs.filter(r => r.eliminated);
    const mTop = tk.length ? mean(tk.map(r => r[k])) : null;
    if (mTop != null) topK.push(mTop);
    if (rest.length) restQual.push(mean(rest.map(r => r[k])));
    if (e.length) elim.push(mean(e.map(r => r[k])));
    const m20 = mean(rs.map(r => r[k])); all20.push(m20);
    if (rs[0]["u" + h] != null) uniA.push(rs[0]["u" + h]);
    if (rs[0]["b" + h] != null) benchA.push(rs[0]["b" + h]);
    if (mTop != null) topKminusAll.push(mTop - m20);
    if (di % h === 0 && mTop != null && rs[0]["b" + h] != null) nonOverlap.push({ top: mTop, all: m20, uni: rs[0]["u" + h], bench: rs[0]["b" + h] });
  });
  const icStat = a => { const v = a.filter(x => !isNaN(x)); const m = mean(v), s = sd(v); return { mean: +m.toFixed(3), hit: +(v.filter(x => x > 0).length / v.length * 100).toFixed(1), t: +(m / (s / Math.sqrt(v.length / h))).toFixed(2), n: v.length }; };
  // 分組：所有未淘汰股依當日評分分五等份
  const quint = [[], [], [], [], []];
  dates.forEach(d => {
    const q = byDate[d].filter(r => !r.eliminated && r[k] != null).sort((a, b) => a.total - b.total);
    q.forEach((r, i) => quint[Math.min(4, Math.floor(i / q.length * 5))].push(r[k]));
  });
  report.horizons[h] = {
    IC_score_qualified: icStat(icQual), IC_score_all20: icStat(icAll),
    IC_rankScore: icStat(icRank), IC_accelScore: icStat(icAccel), IC_sectorScore: icStat(icSector),
    IC_pct10: icStat(icPct10), IC_pct5: icStat(icPct5),
    avg: { topK: mean(topK), restQualified: mean(restQual), eliminated: mean(elim), all20: mean(all20), universe: mean(uniA), bench0050: mean(benchA) },
    topK_beats_all20_rate: topKminusAll.filter(x => x > 0).length / topKminusAll.length * 100,
    quintiles_low_to_high: quint.map(a => +mean(a).toFixed(3)),
    nonOverlap: { n: nonOverlap.length, topK: mean(nonOverlap.map(x => x.top)), all20: mean(nonOverlap.map(x => x.all)), uni: mean(nonOverlap.map(x => x.uni)), bench: mean(nonOverlap.map(x => x.bench)),
      topKcum: nonOverlap.reduce((p, x) => p * (1 + x.top / 100), 1), all20cum: nonOverlap.reduce((p, x) => p * (1 + x.all / 100), 1), unicum: nonOverlap.reduce((p, x) => p * (1 + x.uni / 100), 1), benchcum: nonOverlap.reduce((p, x) => p * (1 + x.bench / 100), 1) }
  };
}
// 分年度（5日）看穩定度
const yearly = {};
dates.forEach(d => {
  const y = d.slice(0, 7) < "2025-07" ? (d.slice(0, 4) + (d.slice(5, 7) < "07" ? "H1" : "H2")) : (d.slice(0, 4) + (d.slice(5, 7) < "07" ? "H1" : "H2"));
  const q = byDate[d].filter(r => !r.eliminated && r.f5 != null);
  if (q.length < 5) return;
  const tk = [...q].sort((a, b) => b.total - a.total).slice(0, 5);
  const all = byDate[d].filter(r => r.f5 != null);
  (yearly[y] ||= { ic: [], top: [], all: [], uni: [] });
  yearly[y].ic.push(spearman(q.map(r => r.total), q.map(r => r.f5)));
  yearly[y].top.push(mean(tk.map(r => r.f5))); yearly[y].all.push(mean(all.map(r => r.f5))); yearly[y].uni.push(all[0].u5);
});
report.halfYear5d = Object.fromEntries(Object.entries(yearly).map(([y, v]) => [y, { days: v.ic.length, IC: +mean(v.ic.filter(x => !isNaN(x))).toFixed(3), topK: +mean(v.top).toFixed(2), all20: +mean(v.all).toFixed(2), universe: +mean(v.uni).toFixed(2) }]));
report.elimRate = +(rows.filter(r => r.eliminated).length / rows.length * 100).toFixed(1);
console.log(JSON.stringify(report, (k, v) => typeof v === "number" ? +v.toFixed(3) : v, 1));
