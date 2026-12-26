# AGENTS.md — ETF 动量轮动策略回测

单文件网页回测工具：在 4 只 ETF 的真实前复权日线上重放「动量轮动 + 波动率目标 + 绝对动量避险」策略。
交付物是 `ETF动量轮动回测Pro.html`（约 1.5MB，内联 ECharts 与行情），双击即用、离线可跑。
权威文档见 `README.md` 与 `需求规格说明书.md`（当前 v2.6）；本文件只是下次会话的恢复入口。

## 怎么跑

```bash
python3 build_pro.py          # 改完源码必须重建单文件版
node run_engine.js            # 生成 engine_result.json（须在 verify.py 之前）
python3 verify.py             # JS 引擎 vs Python 独立实现逐项比对（ALL PASS）
node smoke-test-pro.js        # 无头冒烟（137 项，单跑，勿并发）
node audit-harness-pro.js     # UI 对抗审查
node audit-engine.js          # 引擎级审查
node --max-old-space-size=4096 stress-test-pro.js   # 压力测试（内存敏感，单独跑）
# 注意：jsdom 加载 1.5MB 页面很吃内存；一次只跑一套，输出重定向到文件而非管道
```

需要 Safari / Firefox 把刷新数据写回本地文件时：双击 `启动Pro.command`（起 `serve.py`，仅监听 `127.0.0.1:8765`）。

## 约定与红线

- **不要直接改 `ETF动量轮动回测Pro.html`**（构建产物）。改 `app-pro.html`（界面/逻辑）、`engine.js`（回测/指标）、`data.js`（由 `rebuild_data.js` 生成；休市表源是 `market-calendar.json`），再跑 `build_pro.py`。
- `data.js` 有两条顶层语句：`var ETF_DATA = {...}` 与 `ETF_DATA.extended = {...}`；解析时 Python 用 `JSONDecoder().raw_decode()`、JS 用 `rebuild_data.js` 的 `splitDataJs()`，不要整体 parse。
- 页面默认档位：周五调仓 / 25 日动量 / 波动率目标 18% / 避险开 / 切换成本 0.1% / 无风险利率 2%。改默认值须同步 `smoke-test-pro.js` 的 `PRO_OPTS`、`build_pro.py` 注释与需求规格 §8.2。
- 波动率目标开启时引擎要求避险债券作补足仓位（`engine.js` 会抛错），页面因此锁定避险复选框并显示原因提示；不要单独取消这个约束。
- 行情接口优先 `proxy.finance.qq.com/ifzqgtimg`，失败回退 `web.ifzq.gtimg.cn` 与页面 JSONP；刷新同时抓 4 只轮动标的与对比基准 513500，全部成功才应用。
- 内嵌休市表（v2.6）：`market-calendar.json` 只列周一至周五法定休市日（周末固定休市，调休上班的周末交易所不开市）；`rebuild_data.js` 同步进 `data.js` 的 `ETF_DATA.calendar`；引擎 `options.holidays`、`verify.py`、`audit-engine.js` 三处规则保持一致。每年 12 月新一年休市安排公布后更新该 JSON 并重建。
- 测试基线（2026-12-26）：verify ALL PASS（基准 + 默认档 + 仅避险档 + 两个休市表边界合成情景对拍）；冒烟 137 / UI 对抗 40 / 引擎 36 / 压力 5，共 218 项。加断言后同步 README 基线数字。
- 结构/交互改动后按 `需求规格说明书.md` 与 README 同步更新；`ci_check_build.py` 在 CI 校验「重建产物 == 已提交产物」（忽略构建时间戳行）。
- 版本号同步：文档（`需求规格说明书.md` / README / AGENTS）标 v2.x 时，页面副标题的 `APP_VER`（`app-pro.html`）与 `package.json` version 一并递增；页面显示版本号用于分辨用户手里的新旧副本。

## 当前状态

- 数据截至 2026-12-18（`data.js`，抓取于 2026-12-20）；页面默认档位总收益 +300.89% / 年化 +25.18% / 夏普 1.311 / 最大回撤 -12.58%（基准 20 日档 +260.69% / 22.98%）。
- 已完成：本地服务写回、对比基准刷新修复、控制栏三行重排、近 1/2/3/5/10 年快捷区间、长历史(2013起)、避险锁定提示、避险被并列保持否决的缺陷修复（v2.3）、全部设置与时间区间持久化（v2.4）、关闭本地服务终端时顺带关闭对应网页标签、调仓日边界修复（v2.5：日历末周未走到目标星期时本周不调仓，历史休市短周仍顺延）、内嵌休市表（v2.6：2025–2027 休市安排；末周目标星期休市则当周最后交易日正常调仓；最近交易日判断跳过节假日；页眉展示最近交易日/下一调仓日）。
- 在线版：GitHub Pages https://singhualee.github.io/etf-rotation-backtest/ ，由 `.github/workflows/pages.yml` 在每次推送 `main` 后自动部署 Pro 单文件页。
- 仓库外的盘后自动化任务「ETF回测盘后数据更新」负责每个交易日 16:30 重建内嵌数据（配置不在仓库内）。
- 工作区每日记忆与长期记忆在上级目录 `.workbuddy/memory/`（`MEMORY.md` + `YYYY-MM-DD.md`）。
