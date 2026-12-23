# 十二轮演进复核记录

基线 `d5b386b4`，来源 `finance_discovery/data/runs/2026-12-22-evolution-3markets`。H1、H2、CN1_v2、T11 沿用同日高年化研究存档。默认每市场四套，旧策略保留查询。

## 对账与边界

- FA 日线账户引擎使用冻结研究面板逐日重放。AA1_03 全部 1,015 日净值相同，300 笔平仓。M2、T1、Y3_7、AD1_6 各 1,048 日，最大净值相对误差低于 2.2 × 10⁻¹⁴，平仓分别为 104、111、116、105 笔。AD1_6 与 AD1_1 近期净值逐值相同。未从线上数据库重新采集行情。
- AD402、M01、Y107 的 FA 小时入场分、持仓分和风险单位与审计脚本逐值一致。用研究撮合器核对两种模式共 1,537 条成交的时间、标的、方向数量、价格、原因和杠杆。未对交易所执行进行端到端回放。原有五份活跃 CSV 重导后无差异，16 份合计 3,067 条平仓或减仓记录，均有入场分和因子分组。
- 脚本与规格摘要冲突处以锁定脚本为准。CN1_v2 沿用 5,000 万元门槛，AD1_6 停泊要求 60 日收益有限，允许负值。永续保证金峰值分别记录收盘和盘中口径。
- 前缀因果测试覆盖新增 14 / 18 / 9 个市场因子，三份 Record 校验通过。Python 语法、仓库 flake8 和改动文件 F 类检查通过。临时 PostgreSQL 16 下四组 pytest 共 579 项通过，35 条弃用警告。Web ESLint、vue-tsc 和 Vitest 181 文件共 1,223 项通过。

## 变更清单

[股票](stock-strategies.md)与[永续](binance-paper-trade.md)更新选仓、退出与风控。[因子](factor-library.md)与[绩效](strategy-performance.md)更新冻结归档、成本、压力测试和双向链接。

| 目录 | 变更文件 |
| --- | --- |
| `.` | `AGENTS.md` |
| `docs` | `binance-paper-trade.md`、`evolution-review.md`、`factor-library.md`、`stock-strategies.md`、`strategy-performance.md` |
| `scripts` | `export_factors.py`、`export_performance.py` |
| `src/finance_analysis` | `AGENTS.md` |
| `src/finance_analysis/crypto_strategy` | `catalog.py`、`evolution.py`、`execution.py`、`flexible_leverage.py`、`protection.py`、`research_v2.json`、`service.py`、`simulation.py` |
| `src/finance_analysis/factors` | `evolution.py`、`high_cagr.py`、`perp_evolution.py`、`registry.py`、`round_CN.json`、`round_PERP.json`、`round_US.json` |
| `src/finance_analysis/interfaces/api/v1/schemas` | `performance.py`、`stock_strategies.py` |
| `src/finance_analysis/paper_trade/strategies` | `fa_core_multiscale.py` |
| `src/finance_analysis/performance` | `backtest.py`、`research.json`、`service.py` |
| `src/finance_analysis/performance/ledgers` | `CN-cn_dual20_amihud_idio_s2-fixed.csv`、`US-us_ndx_amihud_idio_s4-fixed.csv`、`US-us_ndx_amihud_upvol_barbell_s4-fixed.csv`、`US-us_ndx_rvol_accel_idio_s4-fixed.csv`、`US-us_sp500_idio_beta_s4-fixed.csv`、`perp_gk_exp_ccgk_early_8h_1x-fixed.csv`、`perp_gk_exp_ccgk_early_8h_1x-flexible.csv`、`perp_macro_squeeze_8h_1x-fixed.csv`、`perp_macro_squeeze_8h_1x-flexible.csv`、`perp_vchan_semivol_8h_1x-fixed.csv`、`perp_vchan_semivol_8h_1x-flexible.csv` |
| `src/finance_analysis/stock_strategies` | `cn_raw.py`、`engine.py`、`evolution.py`、`features.py`、`inputs.py`、`registry.py`、`round_rules.py`、`service.py`、`signals.py` |
| `tests/crypto_strategy` | `test_evolution.py`、`test_exchange_portfolios.py`、`test_fa_core_strategies.py`、`test_flexible_leverage.py`、`test_locked_exits.py`、`test_risk_and_strategy_fixes.py`、`test_simulation.py`、`test_strategy_metadata_rules.py` |
| `tests/factors` | `test_archive.py`、`test_high_cagr.py`、`test_lab.py` |
| `tests/performance` | `test_performance.py` |
| `tests/stock_strategies` | `test_evolution.py`、`test_locked_round.py`、`test_service_api.py` |
| `web` | `AGENTS.md` |
| `web/src/api` | `cryptoStrategy.ts`、`performance.ts` |
| `web/src/components/performance` | `display.ts` |
| `web/src/pages` | `FactorLibraryPage.vue`、`PerformancePage.vue` |
| `web/src/pages/__tests__` | `FactorLibraryPage.test.ts`、`PerformancePage.test.ts` |
| `web/src/pages/market/__tests__` | `CryptoStrategyPage.test.ts` |
| `web/src/utils` | `strategyResearch.ts` |
