# 因子库与 Codex 研究指南

页面位于「策略 → 因子库」，地址 `/strategies/factors?market=CN` 、`US` 或 `PERP`。登录后只读 `GET /api/v1/factors?market=CN&offset=0&run=<实验ID>`，省略 run 默认当前页最新记录，每页 20 条。默认按验证期首个预测周期的有符号 Rank IC 降序。筛选、图表及历史选择只读同一份冻结结果。未评价、无有效配对、零方差均显示空值。

2026-12-26 三市场聚合结果随 Python 包分发，已有库和新库均可直接查看。迁移 `0119_factor_research` 创建共享实验表，后续经离线命令追加。降级会删除该表，降级前需备份。实验与股票策略状态、历史收益、账户和成交完全隔离。无定时器、线上下单、自动启用、前端写入口或运行时动态加载代码。

## 2026-12-26 正交研究

本轮在已有冻结行情与分段上增加 17 项，CN、US、PERP 现有 31、31、23 项。公式和活跃关联见 `factors/orthogonal.py`，旧策略因子继续保留诊断。每日横截面仅使用当时可观测信息，策略的成员排除和交易门控在策略层执行。因子库的广池诊断与策略持仓池不同。

- CN 新增 `neg_ret3`、`neg_intra_20`、`neg_ols_resid_10`、`omi_20`、`trq60`、`neg_pk_vol_20`、`neg_amt_20` 和 `dh60`。
- US 新增 `gap_up_drift_20`、`pullback_dd20`、`ret63`、`ret126` 与 `log_amihud_actual_20`。最后一项优先采用实际成交额，缺失时使用收盘价乘成交量，原有非流动性估算保留。
- PERP 新增 `taker_ofi_12h`、`xs_basis_demand_72h`、`xs_resid_mom_72h` 和 `mom_336h`。按成交额加权计算主动买流，资金费仅在结算小时累计，残差使用滞后一小时的贝塔。

每次变更后重跑下述导出与 `uv run pytest tests/factors -q`，检查各截止日计算、增量追加和全量计算一致。见[本轮复核记录](orthogonal-review-20261226.md)。

## 2026-12-22 三市场研究

用 `?market=PERP&factor=tsmom_multi` 定位因子。关联策略从 `Factor.strategies` 读取，点击可查看对应绩效。保留原注册项，十二轮演进新增 CN 14、US 18、PERP 9 项，该轮三份记录共 23、26、19 项。股票覆盖 2022-10-10 至 2026-12-11，2025 年起验证，周期 1/5/10/20 日。合约覆盖 2026-01-01 至 12-08 完整 UTC 日，7 月起验证，周期 1/3/5 日。美股可切换趋势池与纳指子集。

在 FA 仓库先运行 `uv sync`，再使用研究环境执行 `/Volumes/Twinkle/code/finance_discovery/.research-venv/bin/python scripts/export_factors.py /Volumes/Twinkle/code/finance_discovery`。脚本读取冻结脚本、行情、诊断和逐日 Parquet，重建面板，使用本仓库 .venv 验证 Record。单文件小于 800 KB，每条曲线最多 60 点。基准按各段首日收盘买入持有，未计费。训练矩阵为日截面 Spearman 均值，时序及异池不可比项为空。

旧研究项目的 Rank IC、ICIR、正值比、分组价差和成本沿用研究诊断，Pearson IC 与五组曲线从原型分值和远期收益补算，曲线按等质量分组拆分同分权重。时序展示 63 期滚动 Pearson，广度按原型滚动秩相关，标普开关只报分段时序相关。A 股原型使用连续回踩代理、二值突破和正向最大涨幅，美股使用正向 ATR 与日内最高价，合约为小时模型日末采样，含资金费、滑点及分品种费率。归档统计来自研究面板，注册表独立计算。静态成分存在幸存者偏差，多日标签重叠，2026 年数据仅供回顾，不能作为独立盲测。

美股 `atr_pct` 为正向 `ATR14 / C`，趋势池验证段 20 日 Rank IC 为 +0.0376，扣费后平均价差为 +166.8 bp。历史纳指 P60 策略在趋势池内取正向百分秩。注册表的 ATR 用 14 日真实波幅均值，策略与研究账本使用 Wilder 递推。`high52w_prox` 为 `C / max_252(H)`，分母取 252 个交易日内的盘中最高价。新高策略将接近度与回归趋势、路径质量相乘后除以 100。

新增因子由 `factors/evolution.py` 和 `perp_evolution.py` 计算。按市场使用独立公式和样本，A 股先取已报 ADV20 ≥1 亿元的截面，美股在趋势池内先排名。永续用闭合小时线、已结算年化费率，按 UTC 日末采样。新增单因子诊断用下一开盘到未来开盘，股票单边 10bp，合约 5.5bp，诊断收益未计资金费。完整策略账本另按实际资金费事件分摊。M01 和 Y107 与 `squeeze_macro_12h` 共享挤压信号族，策略自身使用 24 小时回看和 72 小时突破参数。页面只展示当前市场关联。详见[股票策略](stock-strategies.md)及[绩效](strategy-performance.md)。

## Codex 工作循环

1. 先读 [首轮记录](factor-round-01.md) 和历史 JSON。确定市场、目标、相对基准、方向、持有期、样本外起点、搜索预算和拒绝条件，在看结果前冻结。没有新思路时可 Web Search 查论文、作者开源实现与公开复现，记录出处、发布时间、许可、经济机制与可证伪预测，不执行未经审阅的外部代码。
2. 冻结交易日历、日线、历史成分、行业分类及其可用时点。退市和停牌都留在观察集中，不能从最终成分反推。曾经看过的数据只能做开发或时间切分验证。独立验证需要未来新增数据或事先锁定且从未读取的样本。跨阶段按最大持有期清除跨界标签。检查复权、公司行动、缺失退出收益、分市场停牌和限价，无法核实时注明偏差并停止晋级。
3. 查重、注册、验证因子，做全量和增量一致性、前缀不变性、缺值与常数测试。策略只引用 key 和参数。按训练集筛选，做单因子消融、成本加倍、邻近参数和子时段检验。若多轮调整，记录全部尝试数量，在训练区内做滚动验证，最终盲测仅一次。多重比较与收益重叠需另做区块自助法等稳健性检验，当前 ICIR 仅为描述量。
4. 保留全部失败、拒绝和无效结果。根据失败原因改假设，不用验证集优化方向或阈值。达到预注册门槛后，先安排独立、新标识、从空仓开始的前向模拟，另行审查执行约束与风险。该模块只生成离线研究模拟，不给真实账户下指令。

## 重跑与归档

仅在获准的只读 FA 连接上执行 [提取脚本](../scripts/factor_snapshot.sql)。命令中的目录是本地例子，原始输入不入 Git。历史日线会修订，复现应优先使用保留的相同 SHA256 输入。使用锁文件恢复依赖。

```bash
uv sync --frozen
mkdir -p data/factor-lab
# psql 连接由已经配置的 PG 环境提供。使用新文件，避免覆盖冻结输入。
psql -X -q -v ON_ERROR_STOP=1 -f scripts/factor_snapshot.sql > data/factor-lab/reextract.csv
shasum -a 256 data/factor-lab/reextract.csv
uv run python -m finance_analysis.factors list
for market in CN US; do
  uv run python -m finance_analysis.factors run data/factor-lab/observed.csv "$market" \
    --start 2026-11-04 --split 2026-12-01 --horizons 1 3 5 --cost 10 \
    --hypothesis '检验收盘承接、下行韧性、日内相对隔夜是否预测次日起收益，比较短期超跌、多周期动量和波动率收缩。'
done
uv run python -m finance_analysis.factors show src/finance_analysis/factors/round_CN.json
```

重提取后若需复跑，将命令中的 observed.csv 替换为已核对的文件。可用 `--keys downside oversold absorption --params '{"downside":{"n":12}}'` 指定候选和参数。每次运行产生唯一 ID，默认在 DATA_DIR/factor-lab/runs 记录输入指纹、因子版本与公式、假设、配置、代码摘要、数据质量、组合试验及账本。异常也落盘并返回非零。运行环境和 ID 随重跑更新，比较 result 字段。

确认文件不含秘密、绝对路径、用户数据或私有交易，先在隔离库执行 `uv run alembic upgrade head`，再用 `uv run python -m finance_analysis.factors import <已审阅的JSON路径>` 写入显式导出的 DATABASE_URL。导入对所有登录用户可见，重复主键拒绝覆盖。生产发布和写库需单独授权。失败原因可能含输入文件名，导入前也应复核。网页无需勾选或发布步骤。

## Python 接口

输入为交易日 × 规范证券代码的对齐 DataFrame 字典。只给决策时已知的字段。日线可用 FA Quant 的 Qlib 导出 source/daily.csv，补充 market、data_source、generated_at 和 market_regime 后传给 prepare，支持 instrument/datetime 或 code/date。generated_at 为当天成分快照带时区时间，接受 PostgreSQL 时间戳和 ISO 8601 时间点。只有日期或未注明时区的时间会被拒绝，空值表示当日无资格。补充 benchmark、sector 时提供逐日对应的指数水平，不能用当前行业映射倒填。OI、多空比、主动买入比和资金费率由调用方按当时发布时间对齐到已闭合分桶，缺失不填零。主应用复用 Quant 校验和工件存储，Qlib 训练仍在隔离 Worker。

```python
import pandas as pd
from finance_analysis.factors.registry import Engine, Factor, REGISTRY, register
from finance_analysis.factors.research import prepare
from finance_analysis.factors.evaluation import combine, evaluate, search
from finance_analysis.factors.simulation import targets, simulate

frames, regimes, audit = prepare(pd.read_csv("data/factor-lab/observed.csv"), "CN")
register(Factor("slow_reversal", "慢反转", "反转", "−Rₙ", "反向检验", ("close",),
                lambda x, n: -x["close"].pct_change(n, fill_method=None),
                params={"n": 10}, history=lambda n: n))
engine = Engine("CN", frames)
engine.check("slow_reversal", [60, 90])
mask = frames["eligible"]
values = {k: x.where(mask) for k, x in engine.batch(["slow_reversal", "downside"]).items()}
score = combine(values, {"slow_reversal": 1, "downside": 2}, condition=mask)
train = score.loc["2026-11-04":"2026-11-30"].index
test = score.loc["2026-12-01":].index
opens = frames["open"].where(frames["volume"] > 0)
trials = search({k: x.loc[train] for k, x in values.items()}, opens.loc[train])
stats = evaluate(score.loc[test], opens.loc[test], regimes=regimes)
weight = targets(score.loc[test], top=20, entry=score.gt(0), exit=score.lt(-0.3),
                 exposure=0.8, environment=regimes.ne("RISK_OFF").reindex(test, fill_value=False))
ledger = simulate(weight, opens.loc[test], frames["close"].loc[test], "CN")
```

正式扩展在 registry.py 注册，修改语义时提升版本，历史定义随记录冻结。Engine.get 支持参数覆盖，batch 共享当前实例缓存。append 只接受同列的新交易日，按 history 给出的前置长度重算尾部，未声明则完整重算。历史修订和成分列变化需新建实例。自定义因子不得读全样本统计、未来列、负向 shift 或外部可变状态。check 比较截断前后相同日期的值，未指定切点会逐日前缀验证。CLI 自动检查分割点与最后一天，不能替代全量检查和源码审查。

## 指标与模拟口径

CLI 和 `research.run` 保留零成交日的交易日期，将该日开盘价视为不可成交，标签、组合搜索和模拟统一使用此口径。
执行日无成交时订单受阻，不根据次日成交量改变信号日的候选、递补或重新分配权重。
以下为通用 CLI 口径。12 月 22 日的冻结档案按上述原型口径单独导出。

- t 日收盘后决策，标签为 O(t+h+1)/O(t+1)−1。训练、验证各自生成标签，保留交易日缺口。缺失配对不计 IC，分组依据当时分值，收益对可观测成员取均值，缺失退出可能造成偏差。分组曲线按信号日显示单期远期收益，不能连乘为组合净值。
- 截面按日计算 Pearson IC 与平均秩 Spearman IC。时序按标的跨期相关后取均值，IC 曲线按最多 20 日滚动，稳定性按 20 期分块。ICIR 为 IC 均值除样本标准差，未年化。环境用当日已发布标签分层。
- 五组按秩分位划分，同值不拆分。截面诊断为 Q5 减 Q1，时序以最近 20 期自身分位分组，报告高低状态收益差和高多低空、其余空仓的择时净收益。成本按 h 个错期目标组合的绝对权重变化收取，含建仓与清算，不含权重漂移。真实融券供给、滑点及冲击未模拟。
- combine 逐日双侧缩尾、可选 groups 行业内去均值、标准化后按绝对权重和归一化，可传负权重。组合筛选只比较截面因子，热图为日秩相关均值，冗余门槛用日秩相关绝对值的均值。首个预测周期为搜索目标。每个组合与单项按相同资产掩码比较。
- 多头模拟按实际持仓漂移计算买卖，先卖后买并预留费用，旧持仓缺开盘价时暂沿用前次有效开盘估值。复用股票策略 executable 的开盘涨跌停代理，连续份额、无杠杆，末日未能清算会显示剩余持仓。缺历史 ST、手数、公司行动逐笔证据，不能据此认定可交易。合约支持因子计算与诊断，账户模拟未处理保证金、强平和资金费结算。
