// 比較多組評分參數：同一套 core.js 評分函式，只換 params。
// 前段（2024-12 ~ 2025-11）當「樣本內」，後段（2025-12 ~ 2026-11）當「樣本外」，避免只是調參調到剛好。
const fs = require("fs"), vm = require("vm"), path = require("path");
const [root, pricesPath] = process.argv.slice(2);
const dataSrc = fs.readFileSync(path.join(root, "assets/data.js"), "utf8").replace(/^﻿/, "");
const core = fs.readFileSync(path.join(root, "assets/core.js"), "utf8");
const slice = (a, b) => core.slice(core.indexOf(a), core.indexOf(b));
const ctx = {}; vm.createContext(ctx);
vm.runInContext(dataSrc.replace(/\bconst (\w+)\s*=/g, "var $1 =") + "\n" +
  slice("const MAIL_SCORE_DEFAULTS", "function loadMailScoreParams").replace("const MAIL_SCORE_DEFAULTS", "var MAIL_SCORE_DEFAULTS") +
  slice("function mailPct(v)", "function mailScoreAvg(arr)"), ctx);
const D = ctx.MAIL_SCORE_DEFAULTS;

const prices = JSON.parse(fs.readFileSync(pricesPath, "utf8"));
const cal = prices["0050"].d;
const S = {}; for (const [c, p] of Object.entries(prices)) { const cl = {}, a = {}; p.d.forEach((d, i) => { cl[d] = p.c[i]; a[d] = p.a[i]; }); S[c] = { c: cl, a }; }
const universe = Object.keys(prices).filter(c => c !== "0050" && ctx.STOCK_NAMES[c]);
const SPLIT = "2025-12-01";

// 每日候選（與參數無關，先算好）
const days = [];
for (let t = 10; t < cal.length; t++) {
  const date = cal[t], d5 = cal[t - 5], d10 = cal[t - 10];
  const cands = [];
  for (const code of universe) {
    const s = S[code].c;
    if (s[date] == null || s[d5] == null || s[d10] == null) continue;
    cands.push({ code, price: s[date], pct10: (s[date] / s[d10] - 1) * 100, pct5: (s[date] / s[d5] - 1) * 100, close5Ref: s[d5], close10Ref: s[d10] });
  }
  if (cands.length < 50) continue;
  cands.sort((x, y) => y.pct10 - x.pct10);
  const fwd = (code, h) => { if (t + h >= cal.length) return null; const a = S[code].a; const a0 = a[date], a1 = a[cal[t + h]]; return a0 && a1 ? (a1 / a0 - 1) * 100 : null; };
  const top20 = cands.slice(0, 20).map(s => ({ ...s, f5: fwd(s.code, 5), f10: fwd(s.code, 10) }));
  days.push({ date, top20 });
}

const mean = a => a.length ? a.reduce((p, q) => p + q, 0) / a.length : NaN;
const rk = a => { const idx = a.map((v, i) => [v, i]).sort((x, y) => x[0] - y[0]); const r = []; let i = 0; while (i < idx.length) { let j = i; while (j + 1 < idx.length && idx[j + 1][0] === idx[i][0]) j++; for (let k = i; k <= j; k++) r[idx[k][1]] = (i + j) / 2; i = j + 1; } return r; };
const corr = (x, y) => { const mx = mean(x), my = mean(y); let n = 0, dx = 0, dy = 0; x.forEach((v, i) => { n += (v - mx) * (y[i] - my); dx += (v - mx) ** 2; dy += (y[i] - my) ** 2; }); return dx && dy ? n / Math.sqrt(dx * dy) : NaN; };
const sp = (x, y) => corr(rk(x), rk(y));

// sortKey: "total"（評分）或自訂函式（例如純10日漲幅）
function run(params, sortKey = "total") {
  const rankHist = {}; let prev = {};
  const out = { ins: [], oos: [] };
  for (const { date, top20 } of days) {
    const ranks = {}; top20.forEach((s, i) => { ranks[s.code] = i + 1; }); rankHist[date] = ranks;
    const ma = ctx.computeRankMovingAverages(top20, rankHist, date, params.rankMaDays);
    const scored = ctx.computeWeightedScores(top20, prev, params, 20, ma); prev = ranks;
    const fx = Object.fromEntries(top20.map(s => [s.code, s]));
    const rows = scored.map(s => ({ ...s, f5: fx[s.code].f5, f10: fx[s.code].f10, key: typeof sortKey === "function" ? sortKey(s) : s.total }));
    const valid = rows.filter(r => r.f5 != null);
    if (valid.length < 10) continue;
    // 選股池：未淘汰者依 key 排序；若全部被淘汰則當天空手（記為 null）
    const pool = valid.filter(r => !(r.isEliminated || r.incomplete)).sort((a, b) => b.key - a.key);
    const top5 = pool.slice(0, 5);
    const all20_5 = mean(valid.map(r => r.f5));
    const v10 = valid.filter(r => r.f10 != null);
    const rec = {
      ic5: pool.length >= 5 ? sp(pool.map(r => r.key), pool.map(r => r.f5)) : NaN,
      ic10: pool.filter(r => r.f10 != null).length >= 5 ? sp(pool.filter(r => r.f10 != null).map(r => r.key), pool.filter(r => r.f10 != null).map(r => r.f10)) : NaN,
      top5_5: top5.length ? mean(top5.map(r => r.f5)) : null,
      top5_10: top5.filter(r => r.f10 != null).length ? mean(top5.filter(r => r.f10 != null).map(r => r.f10)) : null,
      all20_5, all20_10: v10.length ? mean(v10.map(r => r.f10)) : null,
      elimRate: valid.filter(r => r.isEliminated || r.incomplete).length / valid.length
    };
    (date < SPLIT ? out.ins : out.oos).push(rec);
  }
  const sum = arr => {
    const ic5 = arr.map(r => r.ic5).filter(x => !isNaN(x)), ic10 = arr.map(r => r.ic10).filter(x => !isNaN(x));
    const ex5 = arr.filter(r => r.top5_5 != null).map(r => r.top5_5 - r.all20_5);
    const ex10 = arr.filter(r => r.top5_10 != null && r.all20_10 != null).map(r => r.top5_10 - r.all20_10);
    const sd = a => Math.sqrt(mean(a.map(x => (x - mean(a)) ** 2)));
    return {
      IC5: mean(ic5), IC10: mean(ic10),
      ex5: mean(ex5), win5: ex5.filter(x => x > 0).length / ex5.length * 100,
      t5: mean(ex5) / (sd(ex5) / Math.sqrt(ex5.length / 5)), // 5日報酬重疊，有效樣本約 n/5
      ex10: mean(ex10), top5_5: mean(arr.filter(r => r.top5_5 != null).map(r => r.top5_5)),
      emptyDays: arr.filter(r => r.top5_5 == null).length, elim: mean(arr.map(r => r.elimRate)) * 100
    };
  };
  return { ins: sum(out.ins), oos: sum(out.oos), nIns: out.ins.length, nOos: out.oos.length };
}

const noElim = { elimReturn5dMin: -999, elimReturn5dBuffer: 0.001, elimRankDropMax: 999, elimRankDropBuffer: 1 };
const V = [
  ["A 目前預設 (50/30/20 + 淘汰)", { ...D }],
  ["B 拿掉淘汰規則", { ...D, ...noElim }],
  ["C 只拿掉「5日漲幅<5%」淘汰", { ...D, elimReturn5dMin: -999, elimReturn5dBuffer: 0.001 }],
  ["D 只拿掉「名次掉5名」淘汰", { ...D, elimRankDropMax: 999, elimRankDropBuffer: 1 }],
  ["E 拿掉加速度 (60/0/40)", { ...D, weightRank: 60, weightAccel: 0, weightSector: 40 }],
  ["F 族群為主 (30/10/60)", { ...D, weightRank: 30, weightAccel: 10, weightSector: 60 }],
  ["G 只看族群 (0/0/100)", { ...D, weightRank: 0, weightAccel: 0, weightSector: 100 }],
  ["H 只看名次 (100/0/0)", { ...D, weightRank: 100, weightAccel: 0, weightSector: 0 }],
  ["I 無淘汰 + 60/0/40", { ...D, ...noElim, weightRank: 60, weightAccel: 0, weightSector: 40 }],
  ["J 無淘汰 + 30/10/60", { ...D, ...noElim, weightRank: 30, weightAccel: 10, weightSector: 60 }],
  ["K 無淘汰 + 只看族群", { ...D, ...noElim, weightRank: 0, weightAccel: 0, weightSector: 100 }],
  ["O C + 60/0/40", { ...D, elimReturn5dMin: -999, elimReturn5dBuffer: 0.001, weightRank: 60, weightAccel: 0, weightSector: 40 }],
  ["P C + 40/20/40", { ...D, elimReturn5dMin: -999, elimReturn5dBuffer: 0.001, weightRank: 40, weightAccel: 20, weightSector: 40 }],
  ["Q C + 30/10/60", { ...D, elimReturn5dMin: -999, elimReturn5dBuffer: 0.001, weightRank: 30, weightAccel: 10, weightSector: 60 }],
];
const res = V.map(([name, p]) => ({ name, ...run(p) }));
res.push({ name: "L 基準：純10日漲幅前5名", ...run({ ...D, ...noElim }, s => s.pct10) });
res.push({ name: "M 基準：純5日漲幅前5名", ...run({ ...D, ...noElim }, s => s.pct5) });

const f = (v, d = 2) => isNaN(v) ? "-" : (v >= 0 ? "+" : "") + v.toFixed(d);
console.log(`樣本內 ${res[0].nIns} 天 / 樣本外 ${res[0].nOos} 天（分界 ${SPLIT}）`);
console.log(["方案", "內IC5", "內超額5日", "內勝率", "內t", "外IC5", "外IC10", "外超額5日", "外超額10日", "外勝率", "外t", "淘汰%", "空手天"].join("\t"));
res.forEach(r => console.log([r.name, f(r.ins.IC5, 3), f(r.ins.ex5), r.ins.win5.toFixed(0), r.ins.t5.toFixed(1), f(r.oos.IC5, 3), f(r.oos.IC10, 3), f(r.oos.ex5), f(r.oos.ex10), r.oos.win5.toFixed(0), r.oos.t5.toFixed(1), r.oos.elim.toFixed(0), r.ins.emptyDays + r.oos.emptyDays].join("\t")));
