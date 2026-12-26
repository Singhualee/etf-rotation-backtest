#!/usr/bin/env python3
"""verify.py — 用 Python 独立实现同一策略, 与 engine.js 的结果交叉验证

覆盖内容:
  1) 基准策略(20日动量/周五/零成本/无波动目标/无避险) 与 engine_result.json 顶层字段逐项对拍
  2) 额外情景(来自 engine_result.json 的 scenarios): 页面默认档位(含波动率目标/避险/成本)
     与"仅避险不开波动率目标"档位 —— 两条路径都独立复算, 逐日净值/持仓/调仓/指标对拍

规则要点:
  - 每周固定调仓日(默认周五, 休市顺延当周首个 >= 该星期 的交易日; 历史短周若当周没有则提前至当周最后交易日;
    日历末周结合内嵌休市表(ETF_DATA.calendar.holidays): 若目标星期及之后本周仍开市则本周不提前调仓,
    若目标星期已休市(如周五休市)且行情已走到当周最后交易日, 则当周最后交易日即调仓日)
  - 调仓日收盘比较各 ETF 过去 lookback 个自身交易日涨幅, 切换到最强者
  - 并列处理: 最大值不严格大于当前持仓动量时保持原持仓
  - 绝对动量避险: 最强动量 < floor 时目标改为国债; 此时避险目标无条件切换(不受并列保持限制)
  - 波动率目标: 风险腿仓位 = min(1, target / 20日年化实现波动率), 余额持国债; 调仓日收盘定仓,
    当日收益归旧权重, 换手成本按单边 Σ|Δw|/2 × costRate 计, 建仓不计成本
  - 信号与成交同用收盘价; 无风险利率 rf=2%
"""
import json
import math
import os
import datetime as dt

# 脚本自身所在目录: 不写死绝对路径, 以便在 CI/其他机器上直接运行
DIR = os.path.dirname(os.path.abspath(__file__))
RF = 0.02


def load_data():
    raw = open(f"{DIR}/data.js", encoding="utf-8").read()
    # data.js 含两条顶层语句: var ETF_DATA = {...}; 与 ETF_DATA.extended = {...};
    # 基准回测只用第一条; extended 仅供网页端"长历史(2013起)"模式拼接, 此处忽略。
    data, _ = json.JSONDecoder().raw_decode(raw, raw.index("{"))
    return data


def monday_of(d):
    return d - dt.timedelta(days=d.weekday())


def run(bt_data, opts=None):
    opts = opts or {}
    LB = opts.get("lookback", 20)
    WD = opts.get("rebalanceWeekday", 4)      # 0=周一 ... 4=周五
    COST = opts.get("costRate", 0.0)
    RISK_OFF = opts.get("riskOff")
    VT = opts.get("volTarget", 0.0)
    VLB = opts.get("volLookback", 20)
    HOLIDAYS = set(opts.get("holidays") or [])   # 周一至周五的法定休市日(周末固定休市)

    etfs = bt_data["etfs"]
    K = len(etfs)
    calendar = sorted({d for e in etfs for d in e["dates"]})
    n = len(calendar)
    date_to_idx = {d: i for i, d in enumerate(calendar)}

    ffill = [[None] * n for _ in range(K)]
    own_idx = [[-1] * n for _ in range(K)]
    for k, e in enumerate(etfs):
        pi = -1
        for i, dd in enumerate(calendar):
            while pi + 1 < len(e["dates"]) and e["dates"][pi + 1] <= dd:
                pi += 1
            own_idx[k][i] = pi
            ffill[k][i] = e["closes"][pi] if pi >= 0 else None

    def momentum(i, k):
        idx = own_idx[k][i]
        if idx < LB:
            return None
        return etfs[k]["closes"][idx] / etfs[k]["closes"][idx - LB] - 1

    start = next(i for i in range(n)
                 if all(own_idx[k][i] >= LB for k in range(K)))

    # 调仓日: 与 engine.js 完全一致
    # "当周首个 weekday >= WD 的交易日; 否则: 历史短周取当周最后交易日;
    #  日历末周结合休市表: 目标星期之后仍开市 → 不调仓; 目标星期已休市且已到当周最后交易日 → 调仓"
    reb = set()
    cur_wk, wk_days = None, []

    def week_rebalance_day(monday_date):
        """该自然周理论调仓日: 首个 weekday >= WD 的交易日; 若之后全休市 → 当周最后交易日"""
        last_td = None
        for off in range(5):
            dd = monday_date + dt.timedelta(days=off)
            ds = dd.isoformat()
            if dd.weekday() >= 5 or ds in HOLIDAYS:
                continue
            last_td = ds
            if dd.weekday() >= WD:
                return ds
        return last_td

    def flush_week(is_final_week):
        if cur_wk is None:
            return
        pick = None
        for ix in wk_days:
            if dt.date.fromisoformat(calendar[ix]).weekday() >= WD:
                pick = ix
                break
        if pick is None:
            if is_final_week:
                cand = week_rebalance_day(cur_wk)
                if cand is None or cand > calendar[wk_days[-1]]:
                    return
                pick = date_to_idx.get(cand, wk_days[-1])
            else:
                pick = wk_days[-1]
        reb.add(pick)

    for i in range(start, n):
        wk = monday_of(dt.date.fromisoformat(calendar[i]))
        if wk != cur_wk:
            flush_week(False)
            cur_wk, wk_days = wk, []
        wk_days.append(i)
    flush_week(True)

    first_reb = next(i for i in range(start, n) if i in reb)

    bond_k = -1
    if RISK_OFF:
        codes = [e["code"] for e in etfs]
        if RISK_OFF.get("bondCode") not in codes:
            raise ValueError("riskOff.bondCode 不在标的列表中: " + str(RISK_OFF.get("bondCode")))
        bond_k = codes.index(RISK_OFF["bondCode"])
        if VT > 0 and bond_k < 0:
            raise ValueError("volTarget 需要 riskOff.bondCode 指定避险债券ETF")
    floor = RISK_OFF.get("floor", 0) if RISK_OFF else None

    def realized_vol(i, k):
        if i - VLB < 0:
            return None
        rs = []
        for j in range(i - VLB + 1, i + 1):
            a, b = ffill[k][j - 1], ffill[k][j]
            if a is None or b is None:
                return None
            rs.append(b / a - 1)
        if len(rs) < VLB:
            return None
        m = sum(rs) / len(rs)
        v = sum((x - m) ** 2 for x in rs)
        return math.sqrt(v / (len(rs) - 1)) * math.sqrt(252)

    use_vol = VT > 0
    dates, nav, holding, switches, rebalances = [], [], [], [], []
    held, prev = None, 1.0
    w, pending_cost = None, 0.0

    for i in range(first_reb, n):
        if use_vol:
            w_new = None
            if i in reb:
                best, best_k = -math.inf, -1
                momenta = {}
                for k in range(K):
                    m = momentum(i, k)
                    momenta[k] = m
                    if m is not None and m > best:
                        best, best_k = m, k
                if best_k >= 0:
                    held_before = held
                    chosen, is_riskoff = best_k, False
                    if RISK_OFF and best < floor:
                        chosen = bond_k
                        is_riskoff = chosen != best_k
                    chosen_m = momenta[chosen]
                    # 避险触发时目标无条件生效; 普通轮动要求动量严格大于当前持仓(并列保持)
                    if held is None:
                        switches.append({"date": calendar[i], "from": None, "to": chosen,
                                         "riskOff": is_riskoff, "momenta": momenta})
                        held = chosen
                    elif chosen != held and (is_riskoff or chosen_m > momenta[held]):
                        switches.append({"date": calendar[i], "from": held, "to": chosen,
                                         "riskOff": is_riskoff, "momenta": momenta})
                        held = chosen
                    tw = [0.0] * K
                    if held is not None:
                        if held == bond_k:
                            tw[held] = 1.0
                        else:
                            vol = realized_vol(i, held)
                            if vol is None or vol <= 0:
                                tw[held] = 1.0
                            else:
                                tw[held] = min(1.0, VT / vol)
                                tw[bond_k] = 1.0 - tw[held]
                    vols = [realized_vol(i, k) for k in range(K)]
                    rebalances.append({"date": calendar[i], "from": held_before, "to": held,
                                       "riskOff": is_riskoff and held_before != held,
                                       "momenta": momenta, "vols": vols, "w": tw})
                    tv, had_w = 0.0, w is not None
                    for k in range(K):
                        tv += abs(tw[k] - (w[k] if had_w else 0.0))
                    pending_cost = COST * tv / 2 if had_w else 0.0  # 建仓不计成本
                    w_new = tw
            if held is None:
                v = 1.0
            else:
                r = 0.0
                for k in range(K):
                    if w is not None and w[k] > 0:
                        r += w[k] * (ffill[k][i] / ffill[k][i - 1] - 1)
                v = prev * (1 + r) * (1 - pending_cost)
            if w_new is not None:
                w = w_new
            pending_cost = 0.0
        else:
            v = 1.0 if held is None else prev * ffill[held][i] / ffill[held][i - 1]
            if i in reb:
                best, best_k = -math.inf, -1
                momenta = {}
                for k in range(K):
                    m = momentum(i, k)
                    momenta[k] = m
                    if m is not None and m > best:
                        best, best_k = m, k
                if best_k >= 0:
                    held_before = held
                    chosen, is_riskoff = best_k, False
                    if RISK_OFF and best < floor:
                        chosen = bond_k
                        is_riskoff = chosen != best_k
                    chosen_m = momenta[chosen]
                    if held is None:
                        switches.append({"date": calendar[i], "from": None, "to": chosen,
                                         "riskOff": is_riskoff, "momenta": momenta})
                        held = chosen
                    elif chosen != held and (is_riskoff or chosen_m > momenta[held]):
                        switches.append({"date": calendar[i], "from": held, "to": chosen,
                                         "riskOff": is_riskoff, "momenta": momenta})
                        held = chosen
                        if COST > 0:
                            v *= (1 - COST)
                    vols = [realized_vol(i, k) for k in range(K)]
                    rebalances.append({"date": calendar[i], "from": held_before, "to": held,
                                       "riskOff": is_riskoff and held_before != held,
                                       "momenta": momenta, "vols": vols, "w": None})

        dates.append(calendar[i])
        nav.append(v)
        holding.append(-1 if held is None else held)
        prev = v

    benchmarks = [[ffill[k][i] / ffill[k][first_reb] for i in range(first_reb, n)] for k in range(K)]
    # ---- 纯对比基准(独立通道: 不参与选股/调仓/成本/等权, 也不进入 calendar 与起点判定) ----
    compare, compare_start, compare_codes = [], [], []
    cmp_raw = bt_data.get("compare")
    if cmp_raw and cmp_raw.get("dates") and cmp_raw.get("closes"):
        cdates, ccloses = cmp_raw["dates"], cmp_raw["closes"]
        px, pi = [], -1
        for i in range(n):
            while pi + 1 < len(cdates) and cdates[pi + 1] <= calendar[i]:
                pi += 1
            px.append(ccloses[pi] if pi >= 0 else None)
        ci = next((i for i in range(first_reb, n) if px[i] is not None), None)
        if ci is not None:
            compare.append([None if i < ci else px[i] / px[ci] for i in range(first_reb, n)])
            compare_start.append(ci - first_reb)
            compare_codes.append(cmp_raw.get("code", ""))
    # 等权持有(5%带宽再平衡): 期初各25%买入后持有,
    # 任一ETF权重偏离25%超过5个百分点(权重<20%或>30%)时, 当日收盘再平衡回等权
    band_units = [0.25 / ffill[k][first_reb] for k in range(K)]
    band_equal_nav, band_reb_count = [], 0
    for i in range(first_reb, n):
        vv = sum(band_units[k] * ffill[k][i] for k in range(K))
        need = any(abs(band_units[k] * ffill[k][i] / vv - 0.25) > 0.05 for k in range(K))
        if need:
            band_units = [vv / (K * ffill[k][i]) for k in range(K)]
            band_reb_count += 1
        band_equal_nav.append(vv)

    # 指标
    rs = [nav[i] / nav[i - 1] - 1 for i in range(1, len(nav))]
    m = sum(rs) / len(rs)
    sd = math.sqrt(sum((x - m) ** 2 for x in rs) / (len(rs) - 1))
    peak, max_dd, dd_sq = nav[0], 0.0, 0.0
    for v2 in nav:
        peak = max(peak, v2)
        dd = 1 - v2 / peak
        max_dd = max(max_dd, dd)
        dd_sq += dd * dd
    cur_dd = 1 - nav[-1] / max(nav)
    total = nav[-1] / nav[0] - 1
    annualized = (nav[-1] / nav[0]) ** (252 / (len(nav) - 1)) - 1
    sharpe = (m - RF / 252) / sd * math.sqrt(252)
    # 溃疡指数: 日频回撤深度的均方根(惩罚深度与持续时间); 马丁比率 = 超额年化收益 / 溃疡指数
    ulcer = math.sqrt(dd_sq / len(nav))
    calmar = annualized / max_dd if max_dd > 0 else None
    martin = (annualized - RF) / ulcer if ulcer > 0 else None

    week_end = {}
    for i in range(len(nav)):
        wk = monday_of(dt.date.fromisoformat(dates[i]))
        week_end[wk] = i
    idxs = [week_end[w2] for w2 in sorted(week_end)]
    wins, prev_ref = 0, nav[0]
    for li in idxs:
        if li > 0:
            if nav[li] / prev_ref - 1 > 0:
                wins += 1
            prev_ref = nav[li]
    weeks = len([li for li in idxs if li > 0])

    return {
        "firstDate": dates[0], "lastDate": dates[-1], "nDays": len(dates),
        "nav": nav, "holding": holding,
        "compare": compare, "compareStart": compare_start, "compareCodes": compare_codes,
        "bandEqualNav": band_equal_nav, "bandRebCount": band_reb_count,
        "benchmarks": benchmarks,
        "switches": [{"date": s["date"], "from": s["from"], "to": s["to"],
                      "riskOff": s.get("riskOff", False)} for s in switches],
        "rebalances": [{"date": r["date"], "from": r["from"], "to": r["to"],
                        "riskOff": r["riskOff"], "momenta": r["momenta"]} for r in rebalances],
        "metrics": {
            "total": total, "annualized": annualized, "vol": sd * math.sqrt(252),
            "sharpe": sharpe, "maxDD": max_dd, "currentDD": cur_dd,
            "calmar": calmar, "ulcer": ulcer, "martin": martin,
            "weeklyWinRate": wins / weeks if weeks else 0,
            "switches": len(switches) - 1,  # 不含建仓
        },
    }


METRIC_KEYS = ("total", "annualized", "vol", "sharpe", "maxDD", "currentDD",
               "calmar", "ulcer", "martin", "weeklyWinRate", "switches")


def main():
    data = load_data()
    py = run(data)
    js = json.load(open(f"{DIR}/engine_result.json", encoding="utf-8"))

    ok = True

    def cmp(name, a, b, tol=1e-9):
        nonlocal ok
        if a is None or b is None:
            good = (a is None) == (b is None)
        else:
            good = abs(a - b) <= tol
        ok = ok and good
        print(f"  {'PASS' if good else 'FAIL'}  {name}: py={a!r} js={b!r}")
        return good

    def eq(name, a, b):
        nonlocal ok
        good = a == b
        ok = ok and good
        print(f"  {'PASS' if good else 'FAIL'}  {name}: py={a} js={b}")
        return good

    print("== 基本信息 ==")
    for k in ("firstDate", "lastDate", "nDays"):
        eq(k, py[k], js[k])

    print("== 净值序列 ==")
    if len(py["nav"]) != len(js["nav"]):
        ok = False
        print(f"  FAIL  长度不一致 py={len(py['nav'])} js={len(js['nav'])}")
    else:
        diff = max(abs(a - b) for a, b in zip(py["nav"], js["nav"]))
        cmp("净值最大绝对偏差", diff, 0, 1e-10)
        diff_he = max(abs(a - b) for a, b in zip(py["bandEqualNav"], js["bandEqualNav"]))
        cmp("等权5%带宽再平衡净值最大绝对偏差", diff_he, 0, 1e-10)
        cmp("等权5%带宽再平衡次数", py["bandRebCount"], js["bandRebCount"], tol=0.5)
        for k in range(len(py["benchmarks"])):
            db = max(abs(a - b) for a, b in zip(py["benchmarks"][k], js["benchmarks"][k]))
            cmp(f"基准{data['etfs'][k]['code']}净值最大偏差", db, 0, 1e-10)
        for k in range(len(py["compare"])):
            pairs = [(a, b) for a, b in zip(py["compare"][k], js["compare"][k]) if a is not None and b is not None]
            db = max((abs(a - b) for a, b in pairs), default=0.0)
            cmp(f"对比基准{py['compareCodes'][k]}净值最大偏差", db, 0, 1e-10)
            cmp(f"对比基准{py['compareCodes'][k]}起始下标", py["compareStart"][k], js["compareStart"][k], tol=0.5)
        mism = [i for i, (a, b) in enumerate(zip(py["holding"], js["holding"])) if a != b]
        print(f"  {'PASS' if not mism else 'FAIL'}  持仓序列一致 ({len(mism)}处不一致)")
        if mism:
            ok = False

    print("== 调仓记录 ==")
    py_sw = py["switches"]
    js_sw = js["switches"]
    good = len(py_sw) == len(js_sw) and all(
        a["date"] == b["date"] and a["from"] == b["from"] and a["to"] == b["to"]
        for a, b in zip(py_sw, js_sw))
    ok = ok and good
    print(f"  {'PASS' if good else 'FAIL'}  调仓记录完全一致 (共{len(py_sw)}条, py {len(js_sw)}条)")
    if not good:
        for a, b in list(zip(py_sw, js_sw))[:10]:
            if a != b:
                print("    py:", a, " js:", b)

    print("== 指标 ==")
    for k in METRIC_KEYS:
        cmp(k, py["metrics"][k], js["metrics"][k], tol=1e-9)

    # ---- 额外情景: 避险 / 波动率目标 / 成本 两条路径的独立复算对拍 ----
    # calendarScenarios 为内置休市表边界的小型合成数据(自带 etfs), 同样逐项对拍
    scenario_items = []
    for name, sc in (js.get("scenarios") or {}).items():
        scenario_items.append((name, sc, data))
    for name, sc in (js.get("calendarScenarios") or {}).items():
        scenario_items.append((name, sc, {"etfs": sc.get("etfs")}))
    for name, sc, sc_data in scenario_items:
        opt_disp = dict(sc.get("options") or {})
        if isinstance(opt_disp.get("holidays"), list):
            opt_disp["holidays"] = f"<内嵌休市表 {len(opt_disp['holidays'])} 天>"
        print(f"== 情景 {name} (options={json.dumps(opt_disp, ensure_ascii=False)}) ==")
        ps = run(sc_data, sc.get("options"))
        for k in ("firstDate", "lastDate", "nDays"):
            eq(k, ps[k], sc[k])
        if len(ps["nav"]) != len(sc["nav"]):
            ok = False
            print(f"  FAIL  长度不一致 py={len(ps['nav'])} js={len(sc['nav'])}")
        else:
            dn = max(abs(a - b) for a, b in zip(ps["nav"], sc["nav"]))
            cmp("净值最大绝对偏差", dn, 0, 1e-9)
            mism = [i for i, (a, b) in enumerate(zip(ps["holding"], sc["holding"])) if a != b]
            print(f"  {'PASS' if not mism else 'FAIL'}  持仓序列一致 ({len(mism)}处不一致)")
            if mism:
                ok = False
        ps_sw, js_sw2 = ps["switches"], sc["switches"]
        good = len(ps_sw) == len(js_sw2) and all(
            a["date"] == b["date"] and a["from"] == b["from"] and a["to"] == b["to"]
            and bool(a.get("riskOff")) == bool(b.get("riskOff"))
            for a, b in zip(ps_sw, js_sw2))
        ok = ok and good
        print(f"  {'PASS' if good else 'FAIL'}  调仓记录(含避险标记)完全一致 (共{len(ps_sw)}条 / py {len(js_sw2)}条)")
        pr_rb, js_rb = ps["rebalances"], sc["rebalances"]
        good = len(pr_rb) == len(js_rb) and all(
            a["date"] == b["date"] and a["from"] == b["from"] and a["to"] == b["to"]
            and bool(a["riskOff"]) == bool(b["riskOff"])
            for a, b in zip(pr_rb, js_rb))
        ok = ok and good
        print(f"  {'PASS' if good else 'FAIL'}  每期调仓决策(含 riskOff 标记)完全一致 (共{len(pr_rb)}条 / py {len(js_rb)}条)")
        # 独立规则校验: 调仓日全部动量<0 时, 调仓后必须持有国债(避险不受并列保持限制)
        if "expectRebalanceDates" in sc:
            got_dates = [r["date"] for r in pr_rb]
            eq("调仓日序列符合休市表边界预期", got_dates, sc["expectRebalanceDates"])
        opts = sc.get("options", {})
        ro = opts.get("riskOff")
        if ro:
            codes = [e["code"] for e in sc_data["etfs"]]
            bond_i = codes.index(ro["bondCode"])
            neg = [r for r in pr_rb
                   if r["momenta"] and all(v is not None and v < ro.get("floor", 0) for v in r["momenta"].values())]
            bad = [r for r in neg if r["to"] != bond_i]
            good = bool(neg) and not bad
            ok = ok and good
            print(f"  {'PASS' if good else 'FAIL'}  全部动量<0 的调仓日均持有国债 ({len(neg)}天, 未转国债 {len(bad)}天)")
        for k in METRIC_KEYS:
            cmp(k, ps["metrics"][k], sc["metrics"][k], tol=1e-9)

    print()
    print("总体结论:", "ALL PASS ✓ 双实现一致" if ok else "存在差异, 需排查 ✗")
    print(f"\n策略概要(Python独立实现): 回测区间 {py['firstDate']} ~ {py['lastDate']}, {py['nDays']}个交易日")
    print(f"  总收益率: {py['metrics']['total']*100:.2f}%")
    print(f"  年化收益率: {py['metrics']['annualized']*100:.2f}%")
    print(f"  夏普比率(rf=2%): {py['metrics']['sharpe']:.3f}")
    print(f"  最大回撤: {py['metrics']['maxDD']*100:.2f}%")
    print(f"  当前回撤: {py['metrics']['currentDD']*100:.2f}%")
    print(f"  卡玛比率: {py['metrics']['calmar']:.3f}")
    print(f"  溃疡指数: {py['metrics']['ulcer']*100:.2f}%")
    print(f"  马丁比率: {py['metrics']['martin']:.3f}")
    print(f"  切换次数: {py['metrics']['switches']}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
