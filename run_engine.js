// run_engine.js — Node 运行 JS 引擎, 输出结果 JSON 供 Python 交叉验证
var fs = require('fs');
var path = require('path');
var dir = __dirname;
eval(fs.readFileSync(path.join(dir, 'engine.js'), 'utf8'));
eval(fs.readFileSync(path.join(dir, 'data.js'), 'utf8'));

var HOLIDAYS = (ETF_DATA.calendar && ETF_DATA.calendar.holidays) || [];
var bt = RotationEngine.runBacktest(ETF_DATA.etfs, { lookback: 20, compare: ETF_DATA.compare, holidays: HOLIDAYS });
var metrics = RotationEngine.computeMetrics(bt, { rf: 0.02 });

// 情景对照: 覆盖 避险/波动率目标/成本 两条路径, 供 verify.py 的 Python 独立实现逐项对拍
function buildScenario(opts, dataEtfs) {
  var sbt = RotationEngine.runBacktest(dataEtfs || ETF_DATA.etfs, opts);
  var sm = RotationEngine.computeMetrics(sbt, { rf: 0.02 });
  return {
    options: opts,
    firstDate: sbt.dates[0],
    lastDate: sbt.dates[sbt.dates.length - 1],
    nDays: sbt.dates.length,
    nav: sbt.nav,
    holding: sbt.holding,
    switches: sbt.switches.map(function (s) {
      return { date: s.date, from: s.from, to: s.to, riskOff: !!s.riskOff };
    }),
    rebalances: sbt.rebalances.map(function (r) {
      return { date: r.date, from: r.from, to: r.to, riskOff: !!r.riskOff };
    }),
    metrics: {
      total: sm.total, annualized: sm.annualized, vol: sm.vol, sharpe: sm.sharpe,
      maxDD: sm.maxDD, currentDD: sm.currentDD, calmar: sm.calmar,
      ulcer: sm.ulcer, martin: sm.martin, weeklyWinRate: sm.weeklyWinRate, switches: sm.switches,
    },
  };
}

var out = {
  firstDate: bt.dates[0],
  lastDate: bt.dates[bt.dates.length - 1],
  nDays: bt.dates.length,
  nav: bt.nav,
  holding: bt.holding,
  compare: bt.compare,
  compareStart: bt.compareStart,
  compareCodes: bt.compareCodes,
  bandEqualNav: bt.bandEqualNav,
  bandRebCount: bt.bandRebCount,
  benchmarks: bt.benchmarks,
  switches: bt.switches.map(function (s) {
    return { date: s.date, from: s.from, to: s.to };
  }),
  metrics: {
    total: metrics.total,
    annualized: metrics.annualized,
    vol: metrics.vol,
    sharpe: metrics.sharpe,
    maxDD: metrics.maxDD,
    currentDD: metrics.currentDD,
    calmar: metrics.calmar,
    ulcer: metrics.ulcer,
    martin: metrics.martin,
    weeklyWinRate: metrics.weeklyWinRate,
    switches: metrics.switches,
  },
  scenarios: {
    defaultTier: buildScenario({ lookback: 25, rebalanceWeekday: 4, volTarget: 0.18, costRate: 0.001,
      riskOff: { floor: 0, bondCode: '511260' }, holidays: HOLIDAYS }),
    riskOffNoVol: buildScenario({ lookback: 25, rebalanceWeekday: 4, costRate: 0.001,
      riskOff: { floor: 0, bondCode: '511260' }, holidays: HOLIDAYS }),
  },
};

// 休市表边界情景(小型合成数据, 供 verify.py 逐日对拍):
//   A) 数据只到周四 2026-12-24, 周五 2026-12-25 正常开市 → 本周不提前调仓
//   B) 数据到周四 2026-12-31, 周五 2027-01-01 为休市日 → 当周最后交易日周四正常调仓
function synthEtfs(dates) {
  return [
    { code: 'A', label: '资产A', dates: dates, closes: dates.map(function (_, i) { return +(100 * Math.pow(1.001, i)).toFixed(4); }) },
    { code: 'B', label: '资产B', dates: dates, closes: dates.map(function (_, i) { return +(100 * Math.pow(1.002, i)).toFixed(4); }) },
    { code: '511260', label: '国债', dates: dates, closes: dates.map(function () { return 100; }) },
  ];
}
var week1 = ['2026-12-14', '2026-12-15', '2026-12-16', '2026-12-17', '2026-12-18'];
var week2 = ['2026-12-21', '2026-12-22', '2026-12-23', '2026-12-24'];
var fullWeek2 = week2.concat(['2026-12-25']);
var week3 = ['2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31'];
out.calendarScenarios = {
  finalWeekBeforeOpenFriday: (function () {
    var etfs = synthEtfs(week1.concat(week2));
    var sc = buildScenario({ lookback: 2, rebalanceWeekday: 4, holidays: HOLIDAYS }, etfs);
    sc.etfs = etfs;
    sc.expectRebalanceDates = ['2026-12-18'];
    return sc;
  })(),
  finalWeekFridayHoliday: (function () {
    var etfs = synthEtfs(week1.concat(fullWeek2).concat(week3));
    var sc = buildScenario({ lookback: 2, rebalanceWeekday: 4, holidays: HOLIDAYS }, etfs);
    sc.etfs = etfs;
    sc.expectRebalanceDates = ['2026-12-18', '2026-12-25', '2026-12-31'];
    return sc;
  })(),
};
fs.writeFileSync(path.join(dir, 'engine_result.json'), JSON.stringify(out));
console.log('JS引擎完成: ' + bt.dates.length + ' 天, ' + bt.switches.length + ' 次调仓事件(含建仓)');
console.log('总收益=' + (metrics.total * 100).toFixed(4) + '% 年化=' + (metrics.annualized * 100).toFixed(4) + '% 夏普=' + metrics.sharpe.toFixed(6) + ' 最大回撤=' + (metrics.maxDD * 100).toFixed(4) + '%');
console.log('卡玛=' + (metrics.calmar === null ? '—' : metrics.calmar.toFixed(6)) + ' 溃疡指数=' + (metrics.ulcer * 100).toFixed(4) + '% 马丁比率=' + (metrics.martin === null ? '—' : metrics.martin.toFixed(6)));
