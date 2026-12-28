# 2026-12-26 三市场正交策略复核

基线 `4f215ccc`，分支 `feat/orthogonal-3x4-strategies-20261226`。研究轮次为 [2026-12-26-orthogonal-high-cagr](https://data.ahri.cool/research/2026-12-26-orthogonal-high-cagr/)。本地对账使用同名冻结目录，未发布报告或变更线上账户。链接为规格指定地址。

## 账户和版本

| 市场 | 保留 | 转入历史 | 新增 |
| --- | --- | --- | --- |
| CN | H1、CN1_v2 | H2 | C2_P3_03 · `cn_capitulation_mr_s2` |
| CN | 同上 | AA1_03 | C1_11 · `cn_mainboard10_lowvol_s2` |
| US | M2、T1 | Y3_7 | P3S_04 · `us_non_ndx_gap_drift_s3` |
| US | 同上 | AD1_6 | P2R_08 · `us_non_ndx_pullback_barbell_s5` |
| PERP | AD402、T11、M01、Y107、SOXL_SQBOX | 无（合约改为仅新增不退役，突破 4 套限制） | P6A06 · `perp_crypto5_ofi_carry_12h_1x` |
| PERP | 同上 | 无 | S4B05 · `perp_lead15_xs_rv_24h_1x` |

股票四新账户从 2026-12-26 起首个有效交易日独立空仓启动。原账户、历史定义和 CSV 保留。合约取消对 M01、Y107 的退役，改为仅新增 P6A06、S4B05（ACTIVE_CATALOG 开放全部 7 套活跃合约：AD402、T11、M01、Y107、P6A06、S4B05、SOXL_SQBOX）。无需迁移。已用基线模块比对全部 8 套原合约的配置、评估周期、杠杆参数、展示规则与元数据，含 SOXL_SQBOX，逐项一致。两份研究 JSON 原有记录均未改变。

## 规格文字和可执行参数

为复现冻结成交，以下两处使用实际生成账本的配置。若改用文字值，需要以新版本重跑研究。

- `us/pass2_refine.py` 中 P2R_08 的持有期限为 10 个交易日，建仓日计第 1 日。规格文字为 12 日。MA20 回升退出从持有第 4 日开始。
- `perp/pass6_strategies.py` 中 P6A06 继承 `pass5_strategies.py` 的 P5A17。停滞退出为 4,320 分钟且浮盈低于 0.20R、尚未锁盈，2.8R 减仓 30%，4R 起追踪 1.90R。规格文字为 60 小时、2.6R、3.8R 和 1.85R。2.6R 在实际配置中为初始止损倍数。

## 冻结账本复核

表内成交数包含买卖、合约分批成交。CSV 按平仓或部分平仓记一行，未平仓部分仍进入研究净值。两个误差列均为绝对值的最大值，成交不符按逐笔计数。

| 研究 ID 与模式 | 日数 | 成交数 | CSV 行 | 净值或权益误差 | 现金或钱包误差 | 成交不符 | 小时分误差 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| C2_P3_03 | 1,015 | 988 | 493 | 0 | 0 | 0 | — |
| C1_11 | 1,015 | 254 | 127 | 0 | 0 | 0 | — |
| P3S_04 | 1,048 | 224 | 112 | 0 | 0 | 0 | — |
| P2R_08 | 1,048 | 1,023 | 511 | 0 | 0 | 0 | — |
| P6A06 固定 1× | 343 | 250 | 135 | 0 | 0 | 0 | 0 |
| P6A06 灵活 | 343 | 250 | 135 | 0 | 0 | 0 | 0 |
| S4B05 固定 1× | 343 | 637 | 338 | 0 | 0 | 0 | 0 |
| S4B05 灵活 | 343 | 642 | 341 | 0 | 0 | 0 | 0 |

- 股票由研究脚本提供冻结行情、交易日、基准、ATR 及均线等输入，FA 计算因子、排序、门控和进出场，逐日调用 `engine.advance`。逐笔比对信号日、成交日、方向、代码、价、量、费用和中英文原因映射。另核对 A 股每日持股数量、美股 5,985 行持仓明细以及已平仓损益。净值和现金阈值为 1e−7。两套 A 股分别买入 495、127 次。
- 合约每套逐点核对 9,343 个小时的入场分、留仓分和风险单位，覆盖 5 和 15 个合约。导出器从 FA 读取运行参数、合约顺序和簇编号，与冻结配置核对后，将 FA 分值传给研究 `simulate_p5`。逐模式重放 492,900 根分钟线，逐笔对照时间、合约、有符号数量、价格、原因和杠杆，逐日对照权益和钱包。最后一个 UTC 日止于 2026-12-09 07:00。所有 CSV 按双精度回读比对。
- 验证范围为冻结数据和离线撮合。在线股票按当时同步池及可用日线运行。合约运行时通过合成行情测到模拟组合发布，未在交易所发送指令，未用线上 Trader 独立重放全年。实时滑点、费用、资金费、缺失行情、手数精度和账户权益均可能造成差异。滚动回撤按模型权益的分钟观察值计算，灵活实户权益与模型可不同。沿用冻结 `bt_bph` 的实际分钟根数，分别为 192/576 和 144/432 分钟两档，短窗回撤低于 2% 满 96 或 72 根后才可恢复。
- 因子库新增 CN 8、US 5、PERP 4 项，含基础动量、反转及与旧估算分离的美股成交额口径。三份记录分别为 31、31、23 项。前缀及增量测试验证未来输入不会改变此前结果。原训练和验证区间已见，静态成分存在幸存者偏差。

## 完整净值统计

CAGR 和最大回撤单位为百分比。合约持有天数与日均交易次数按冻结灵活模式摘要列示，固定行不借用灵活模式的统计。A 股日均以平仓计，美股以成交计，合约以完整交易计。

| ID 与模式 | CAGR | 最大回撤 | Sharpe | Calmar | 平均持有天数 | 日均交易 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| C2_P3_03 | 82.11 | −20.10 | 2.036 | 4.085 | 3.48 | 0.486 |
| C1_11 | 35.91 | −17.61 | 1.646 | 2.040 | 10.40 | 0.125 |
| P3S_04 | 42.54 | −23.82 | 1.297 | 1.786 | 23.12 | 0.214 |
| P2R_08 | 43.42 | −19.93 | 1.541 | 2.179 | 6.64 | 0.976 |
| P6A06 灵活 | 249.62 | −29.23 | 2.346 | 8.540 | 1.90 | 0.336 |
| P6A06 固定 | 49.69 | −18.93 | 2.096 | 2.624 | — | — |
| S4B05 灵活 | 199.92 | −29.32 | 2.074 | 6.819 | 2.70 | 0.879 |
| S4B05 固定 | 51.74 | −9.99 | 2.290 | 5.178 | — | — |

## 四策略等权组合与重合度

合约等权组合只含 AD402、T11、P6A06、S4B05。取涉及新策略的五对比较各列最大值，双在仓列只含双方均持仓的日期。各列最大值可以来自不同策略对。

| 市场 | CAGR | 最大回撤 | Sharpe | Calmar | 日持仓 Jaccard | 双在仓 Jaccard | 同日买入重合 | 日收益相关 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| CN | 77.86% | −8.76% | 3.176 | 8.884 | 0.049% | 0.153% | 0% | 0.2125 |
| US | 77.57% | −13.69% | 2.377 | 5.668 | 3.338% | 4.159% | 6.731% | 0.5191 |
| PERP | 479.46% | −16.34% | 4.141 | 29.340 | 10.000% | 17.449% | 12.644% | 0.3450 |

C1_11 的 T+2 和剔除前五笔年化为 12.53% 与 12.95%，研究 `promotion_checks` 两项为 false。P2R_08 的 15 年年化仅 3.50%。原有 T11 与 AD402 双在仓 Jaccard 为 20.89%，超过 20% 参考线，按研究约定单列。保留用户指定阵容，这些结果限制对稳健性及去同质化的解读。

## 复现

从 FA 根目录执行，指定的研究目录需有冻结脚本、行情、账本和原研究解释器。绩效导出默认只更新六套新策略。

```bash
R=/Volumes/Twinkle/code/finance_discovery
"$R/.research-venv/bin/python" -B scripts/export_factors.py "$R" CN US PERP
uv run python -B scripts/export_performance.py "$R"
```

## 测试回执

| 检查 | 实测 |
| --- | --- |
| `uv run pytest -q tests/factors tests/performance tests/stock_strategies tests/crypto_strategy` | 独立临时 PostgreSQL 16.15，624 通过，38 条警告，无跳过，24.08 秒 |
| `pnpm --dir web run lint` | 通过 |
| `pnpm --dir web exec vue-tsc --noEmit` | 通过 |
| `pnpm --dir web run test` | 184 个文件，1,233 项通过，90.80 秒。jsdom 有 Canvas 提示 |
| `uv run ./scripts/ci_gate.sh flake8` | 通过。额外按相同的 E9、F63、F7、F82 检查 src、tests 和三个导出与重放脚本也通过 |
| `uv run flake8` | 未通过，退出码 1。基线 192,837 条，最终 193,023 条 |
| `git diff --check` | 通过 |

裸跑 flake8 在两次检查中均扫描了 `.venv` 并产生 167,518 条诊断。其余文件从 25,319 条变为 25,505 条，79 列 E501 净增 193 条，E231 减少 7 条。按仓库约定的 120 列检查全部改动 Python 文件，新增文件和改动行共 0 条，原有未动行仍有 75 条。未改写全仓检查规则或批量排版无关代码。

数据库测试使用独立容器，将 `QUANT_TEST_DATABASE_URL`、`STOCK_STRATEGY_TEST_POSTGRES_URL`、`TEST_POSTGRES_URL` 指向同一临时测试库。测试结束已删除该容器，确认本机 59764 端口无监听。

## 改动清单

共 69 个文件，修改 53 个，新增 16 个。目录均相对本工作树根目录。

| 目录 | 修改 | 新增 |
| --- | --- | --- |
| `.` | `AGENTS.md` | — |
| `docs` | `binance-live-trade.md`、`binance-paper-trade.md`、`factor-library.md`、`stock-strategies.md`、`strategy-performance.md` | `orthogonal-review-20261226.md` |
| `scripts` | `export_factors.py`、`export_performance.py` | `orthogonal_replay.py` |
| `src/finance_analysis` | `AGENTS.md` | — |
| `src/finance_analysis/crypto_strategy` | `catalog.py`、`commands.py`、`evolution.py`、`execution.py`、`protection.py`、`research_v2.json`、`simulation.py` | `orthogonal.py` |
| `src/finance_analysis/factors` | `evolution.py`、`high_cagr.py`、`registry.py`、`round_CN.json`、`round_PERP.json`、`round_US.json` | `orthogonal.py` |
| `src/finance_analysis/interfaces/api/v1/schemas` | `stock_strategies.py` | — |
| `src/finance_analysis/paper_trade/strategies` | `fa_core_multiscale.py` | — |
| `src/finance_analysis/performance` | `backtest.py`、`research.json` | — |
| `src/finance_analysis/performance/ledgers` | — | `CN-cn_capitulation_mr_s2-fixed.csv`、`CN-cn_mainboard10_lowvol_s2-fixed.csv`、`US-us_non_ndx_gap_drift_s3-fixed.csv`、`US-us_non_ndx_pullback_barbell_s5-fixed.csv`、`perp_crypto5_ofi_carry_12h_1x-fixed.csv`、`perp_crypto5_ofi_carry_12h_1x-flexible.csv`、`perp_lead15_xs_rv_24h_1x-fixed.csv`、`perp_lead15_xs_rv_24h_1x-flexible.csv` |
| `src/finance_analysis/stock_strategies` | `engine.py`、`evolution.py`、`features.py`、`registry.py`、`service.py`、`signals.py` | `orthogonal.py` |
| `tests/crypto_strategy` | `test_evolution.py`、`test_fa_core_strategies.py`、`test_flexible_leverage.py`、`test_locked_exits.py`、`test_strategy_metadata_rules.py` | `test_orthogonal.py` |
| `tests/factors` | `test_archive.py`、`test_high_cagr.py`、`test_lab.py` | — |
| `tests/performance` | `test_performance.py` | — |
| `tests/stock_strategies` | `test_cn_raw.py`、`test_daily_scope.py`、`test_evolution.py`、`test_locked_round.py`、`test_service_api.py` | `test_orthogonal.py` |
| `web/src/api` | `cryptoStrategy.ts`、`stockStrategies.ts` | — |
| `web/src/components/crypto-strategy` | `SimulationDetail.vue` | — |
| `web/src/components/performance` | `display.ts` | — |
| `web/src/components/performance/__tests__` | — | `orthogonal.test.ts` |
| `web/src/components/stock-strategies` | `PositionsPlan.vue` | — |
| `web/src/components/stock-strategies/__tests__` | `PositionsPlan.test.ts` | — |
| `web/src/utils` | `strategyResearch.ts` | — |
