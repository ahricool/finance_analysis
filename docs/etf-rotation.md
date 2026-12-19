# A股 ETF 动量轮动

## 功能与边界

ETF Rotation 是独立、规则驱动且可解释的 A 股/美股 ETF 快速轮动模块。它在收盘后计算完整横截面排名、Entry Score、状态与候选，并保存 point-in-time snapshot。

生产信号代表 T 日收盘后才可获得的信息。回测和后续执行必须默认使用 **T+1 Open** 或更晚价格，不能假设以 T 日 Close 成交。

## 数据来源与日线同步

证券与成员读取 PostgreSQL；有限的 ETF 和 benchmark 日线通过 MarketDataService 的 `db_fresh` 读取，不直接调用具体 Provider。
DB 的最新日线达到请求结束日期时直接返回本地区间；落后时读取 DB 历史并批量补最近约 10 个自然日的重叠尾部，按交易日合并，Remote 覆盖同日 DB。
完全没有历史时远程获取本次请求窗口。远程结果仅用于本次计算，不写 `stock_daily`；不检查历史中间缺口、停牌或上市前日期。价格始终使用前复权语义，不重复复权。

ETF Rotation 通过 `get_etf_universe()` / `UniverseRepository` 读取 `cn_index_etf` / `us_index_etf`。
这两个单市场 STRATEGY Universe 是唯一的 curated ETF 成员池，分别被 `cn_daily_sync` / `us_daily_sync` include，日线任务会主动维护其 `stock_daily`。
每周 `reference_data_sync` 不会自动替换 curated ETF membership。池外 benchmark 不会扩大 Daily Sync 范围。

## 固定 Universe

成员保存在 `universe_member`，分类、主题与风险组位于 member metadata。以下为初始参考清单：

| Code | Name | Category | Theme | Risk Group |
| --- | --- | --- | --- | --- |
| 588000.SH | 科创50ETF | BROAD_INDEX | STAR50 | BROAD_GROWTH |
| 159915.SZ | 创业板ETF | BROAD_INDEX | CHINEXT | BROAD_GROWTH |
| 512800.SH | 银行ETF | FINANCE | BANK | FINANCE |
| 512880.SH | 证券ETF | FINANCE | BROKER | FINANCE |
| 159851.SZ | 金融科技ETF | FINANCE | FINTECH | FINANCE |
| 512200.SH | 房地产ETF | REAL_ESTATE_INFRA | REAL_ESTATE | REAL_ESTATE_INFRA |
| 516970.SH | 基建ETF | REAL_ESTATE_INFRA | INFRASTRUCTURE | REAL_ESTATE_INFRA |
| 159928.SZ | 消费ETF | CONSUMER | CONSUMER | CONSUMER |
| 512690.SH | 酒ETF | CONSUMER | LIQUOR | CONSUMER |
| 159996.SZ | 家电ETF | CONSUMER | HOME_APPLIANCE | CONSUMER |
| 512170.SH | 医疗ETF | HEALTHCARE | MEDICAL | HEALTHCARE |
| 159992.SZ | 创新药ETF | HEALTHCARE | INNOVATIVE_DRUG | HEALTHCARE |
| 512400.SH | 有色金属ETF | RESOURCE | NONFERROUS | RESOURCE |
| 517520.SH | 黄金股ETF | RESOURCE | GOLD_MINERS | RESOURCE |
| 516150.SH | 稀土ETF | RESOURCE | RARE_EARTH | RESOURCE |
| 515220.SH | 煤炭ETF | RESOURCE | COAL | RESOURCE |
| 516020.SH | 化工ETF | RESOURCE | CHEMICAL | RESOURCE |
| 159611.SZ | 电力ETF | UTILITY | POWER | UTILITY |
| 159825.SZ | 农业ETF | AGRICULTURE | AGRICULTURE | AGRICULTURE |
| 512480.SH | 半导体ETF | TECHNOLOGY | SEMICONDUCTOR | TECH_HARDWARE |
| 159995.SZ | 芯片ETF | TECHNOLOGY | CHIP | TECH_HARDWARE |
| 515880.SH | 通信ETF | TECHNOLOGY | COMMUNICATION | TECH_HARDWARE |
| 159732.SZ | 消费电子ETF | TECHNOLOGY | CONSUMER_ELECTRONICS | TECH_HARDWARE |
| 159819.SZ | 人工智能ETF | TECHNOLOGY | AI | TECH_SOFTWARE |
| 516510.SH | 云计算ETF | TECHNOLOGY | CLOUD_COMPUTING | TECH_SOFTWARE |
| 159852.SZ | 软件ETF | TECHNOLOGY | SOFTWARE | TECH_SOFTWARE |
| 159869.SZ | 游戏ETF | TMT | GAME | TECH_SOFTWARE |
| 512980.SH | 传媒ETF | TMT | MEDIA | TECH_SOFTWARE |
| 562500.SH | 机器人ETF | ADVANCED_MANUFACTURING | ROBOT | ADVANCED_MANUFACTURING |
| 515970.SH | 工程机械ETF | ADVANCED_MANUFACTURING | CONSTRUCTION_MACHINERY | ADVANCED_MANUFACTURING |
| 515030.SH | 新能源车ETF | AUTO | NEW_ENERGY_VEHICLE | NEW_ENERGY_AUTO |
| 516520.SH | 智能驾驶ETF | AUTO | AUTONOMOUS_DRIVING | NEW_ENERGY_AUTO |
| 159565.SZ | 汽车零部件ETF | AUTO | AUTO_PARTS | NEW_ENERGY_AUTO |
| 159566.SZ | 储能电池ETF | NEW_ENERGY | ENERGY_STORAGE | NEW_ENERGY |
| 515790.SH | 光伏ETF | NEW_ENERGY | PHOTOVOLTAIC | NEW_ENERGY |
| 159326.SZ | 电网设备ETF | NEW_ENERGY | POWER_GRID | NEW_ENERGY |
| 512660.SH | 军工ETF | DEFENSE_SPACE | DEFENSE | DEFENSE_SPACE |
| 563230.SH | 卫星ETF | DEFENSE_SPACE | SATELLITE | DEFENSE_SPACE |
| 563380.SH | 航空航天ETF | DEFENSE_SPACE | AEROSPACE | DEFENSE_SPACE |
| 563320.SH | 通用航空ETF | DEFENSE_SPACE | LOW_ALTITUDE_ECONOMY | DEFENSE_SPACE |

新增或删除 ETF 时更新 `cn_index_etf` / `us_index_etf` 的数据库成员；ETF Rotation 和对应 Daily Sync 都读取同一池，不维护第二套 ETF list。

## Features

所有计算函数位于独立 `etf_rotation` 域，不依赖 Quant Feature Engine：

- `ret_Nd = close[t] / close[t-N] - 1`，N 为 1/3/5/10/20。
- `momentum_acceleration_3d = ret_3d - previous_3d_return`。
- `previous_5d_return = close[t-5] / close[t-10] - 1`。
- `momentum_acceleration_5d = ret_5d - previous_5d_return`。
- `ma10_ratio` 用于绝对趋势门槛；`ma20_ratio` 只用于追高风险。
- 对 log(close) 计算 5/10/15 日近期加权回归；`trend_quality_15d = annualized_slope_15d * trend_r2_15d`。
- `signed_efficiency_ratio_10d` 保留净移动方向，范围约为 -1 到 1。
- `volume_ratio_5d` 为最近 5 根平均 volume / 最近 20 根平均 volume。
- `avg_amount_20d` 为最近 20 根非空 amount 的平均值。
- `realized_vol_20d` 为最近 20 个 close-to-close return 的样本标准差乘 `sqrt(252)`。
- `distance_from_20d_high = close[t] / max(close[t-19:t]) - 1`。

完整计算至少需要 21 根截至 T 日的日线。横截面 rank 中 1 为最强；percentile 中 100 为最强、0 为最弱。

`rank_change_Nd = N 个历史 snapshot 交易日之前的 Composite rank - 当前 Composite rank`，N 为 1/3/5；正值表示改善。

## Momentum 与 Entry Score

Momentum Score 使用横截面 percentile，不直接加权收益：

```text
0.30 * pct_rank_3d
+ 0.35 * pct_rank_5d
+ 0.25 * pct_rank_10d
+ 0.10 * pct_rank_20d
```

Composite 为 Momentum 30% + RS5/10/20 25% + Acceleration 25% + Trend Quality15 15% + Signed ER10 5%。Entry Score 以 Composite 为基础，保留温和单日上涨、放量确认、MA20 偏离和单日暴涨惩罚。

所有权重、阈值、coverage 和候选限制集中在 `etf_rotation/config.py`。

## State 与 Candidates

状态 priority 固定为：`EXHAUSTED > COOLING > EMERGING > STRONG > TRENDING > WEAK > NEUTRAL`。EMERGING 使用 3 日排名改善、Acceleration、RS10 与 10 日正斜率识别刚启动热点。

BUY 要求 Composite Top4、Entry Score 至少 70 且状态为 EMERGING/STRONG/TRENDING。HOLD 要求 Top6、Composite 至少 60，并满足加速度或 5 日收益条件；明显加速度恶化或单日排名坠落直接 EXIT。候选相关性只使用最近 20 个交易日。

## Data readiness 与持久化

默认运行日期是所选市场最近已收盘的交易日。当日有行情的启用 ETF 占比须达到 95%，达到门槛但覆盖不完整时继续并返回警告。历史重跑同样检查目标日行情。

可排名 ETF 占启用池的比例也须达到 95%。正式和预演分别核对标的与基准最近 21 根日线，日期须逐一匹配交易所从 20 日收益起点至 T 日的交易日历。周末和休市日不要求有行情，标的与基准同时缺少一个交易日也会被识别。窗口内错位的标的不参与排名或相关性计算，窗口外缺口不影响此项检查。任一覆盖率不足时任务报错并保留旧快照。

基准缺失或窗口错位时默认返回 `incomplete`，显式设置 `allow_missing_relative_strength=True` 才可在相对强度缺失时按其他可用权重归一化。该选项不放宽标的自身的交易日历要求。

正式排行和对应的市场阶段在一次事务中写入，提交后再失效缓存。若显式允许缺失基准且本次无法计算市场阶段，重跑会同步移除同市场同日的旧阶段，避免与新排行混用。

`etf_momentum_snapshot` 每日保存所有 rankable ETF，唯一约束为 `(trade_date, symbol_id)`。同日重跑通过 PostgreSQL upsert 更新，并在同一事务删除不再 rankable 的同日陈旧行。主要索引覆盖 `(trade_date, entry_score)`、`(symbol_id, trade_date)` 和 `(trade_date, is_candidate, candidate_rank)`。Ranking、Candidates、Detail、History 全部直接查询此 PostgreSQL 表，不读写 Redis。

## Scheduler、手动运行与 API

Celery Beat 任务 `scheduled.etf_rotation_cn` / `scheduled.etf_rotation_us` 默认分别在工作日
18:30 Asia/Shanghai / 21:30 America/New_York 进入 `analysis` queue。时间顺序不是数据正确性的保障，
任务自身总会执行 readiness 检查。正式收盘任务不读取盘中 Preview。

盘中预演 `etf_rotation_preview_cn` / `etf_rotation_preview_us` 在交易日
10:00、11:00、13:00、14:00、14:30 Asia/Shanghai 与 10:00–15:00 America/New_York 每小时整点运行，
与对应市场 Trend Following Preview 同时触发，A 股午休不运行，美股自动适配夏令时。
CN 用 Tencent `real(ETF codes)`，US 用 Yahoo 5 分钟 batch。
腾讯报价有可用时间戳时，上海日期必须等于预演目标日。缺时间戳的兼容报价可用，但不会提供 `data_as_of`。
结果写独立 PostgreSQL 最新 Preview 表（有效期 24h），按市场事务替换，不写正式 snapshot。详见 [Preview 存储](preview-storage.md)。
`BUY/HOLD/EXIT` 仍基于上一交易日正式候选。非交易日 `TaskSkipped`。Preview 数据库写入失败则任务失败。

管理员可在前端点击“手动运行”，或调用：

```http
POST /api/v1/etf-rotation/run
Content-Type: application/json

{"trade_date": null}
```

它只异步提交 Celery，不在 FastAPI request thread 计算。查询接口均需登录：

- `GET /api/v1/etf-rotation/ranking?market=&trade_date=&sort_by=&limit=`
- `GET /api/v1/etf-rotation/candidates?market=&trade_date=&limit=`
- `GET /api/v1/etf-rotation/dates?market=`
- `GET /api/v1/etf-rotation/universe?market=`
- `GET /api/v1/etf-rotation/preview?market=`
- `GET /api/v1/etf-rotation/{code}?market=&limit=60`
- `POST /api/v1/etf-rotation/run`（admin）

`candidates` 返回受 `limit` 限制的 BUY/HOLD `candidates`，以及不受该限制的当日 `exits`；兼容字段
`items` 继续映射到当前 candidates。`dates` 按市场返回已持久化 snapshot 的交易日，降序排列；
`ranking` / `candidates` 不传 `trade_date` 时回落到该市场最新交易日。前端入口为“研究 → ETF动量轮动”，
可用 A股/美股切换和日期选择器查看某一市场某一日的排名与候选。

### Rank 排名走势

排名表格上方使用 ECharts 展示当前 Universe 全部 ETF 的历史 `rank`，Rank 1 位于顶部，
缺失值保留断点，图例分页且可切换显示。正式模式随所选日期截断，Preview 模式允许追加当天预演。
图表独立加载与重试，失败不影响排名表格。

`GET /api/v1/etf-rotation/rank-history?market=CN&days=30` 返回升序 `dates`、
`series[{code,name,ranks}]`、`official_count`、`generated_at`、`preview_date` 和 `preview_time`。
可选 `as_of=YYYY-MM-DD` 指定截止日，`include_preview=false` 仅取正式数据；`days` 范围 1–120。

正式历史直接读取 `etf_momentum_snapshot.rank`，通过 Instrument 关联代码，不重新计算排名。
单条 SQL 先按市场选择最近 N 个存在正式快照的不同交易日，再外连接当前 Universe 的排名，
因此退出 Universe 的历史 ETF 不会重新显示，只有历史成员的 session 仍保留为空点。
不足 N 个 session 时返回实际数量；旧版本 NULL rank 不补算、不前向填充。

只有市场当地当天、状态为 completed 且有条目的数据库 Preview 可以追加，历史 Preview 不纳入。
当天存在正式 ETF 快照时整日优先正式数据，即使单只 ETF 的正式 Rank 缺失也不用 Preview 补值。
Preview 是最多一个额外数据点，不占用 N 个正式 session；以空心点、Tooltip 和页面文字说明标识。
本图不将排名门槛解释为最终候选区：入场/持有门槛、市场状态候选数量上限和风控筛选含义不同。

### 个股详情的 Preview 历史图

ETF Rotation 和 Trend Following 详情在 Preview 模式下立即展示当前数据库 Preview item/snapshot，
再通过原 detail 路由的 `before_trade_date=Preview tradeDate` 参数读取最近 60 个正式快照。
此参数与 `trade_date` 互斥，只返回 `{history: [...]}`；SQL 在 limit 之前应用严格 `<` 条件，
无历史时返回空数组。普通 `trade_date` detail 的精确日期校验与 `<=` 历史截断保持不变。

前端 `detail.history` 只保存正式数据，`detailChartHistory` 追加带 `isPreview` 的临时展示点。
ETF Price/MA、Composite、Rank、RS 和 Trend Rank/Fragility 图均通过日期、Tooltip 的 Preview
文字及空心点标识；Trend 历史状态列表只显示正式快照。历史加载失败保留 Preview 顶部和临时点，
并提供单独重试。Heatmap 历史格子继续按格子日期打开 Official detail。

全局 Rank History / State Heatmap 的同日正式优先逻辑不变；显式 Preview 详情则排除同日正式快照，
保证顶部和图表末点均为用户当前查看的 Preview。不修改 Preview 结果，也不写正式历史表。

### 历史行情与未来收益率

历史详情的日 K 加载至最新可用行情（包含现有盘中临时日 K），并以「查看日 ↓」标出快照日期；
默认展示最新行情，可点击「定位查看日」将历史标记置于绘图区中央，点击「最新行情」返回末端。当日没有 K 线时显示缺失提示，不把标记移到相邻交易日。
趋势跟踪与 Quant 历史详情沿用相同行为。最新日线查询失败或无数据时，回退到数据库已有日线，并提示降级与实际图表截止日；仍不写入行情。

排名表 State 后的「未来 3D / 5D / 10D / 20D」为所选日收盘至未来第 N 个市场交易日收盘的收益率，
公式为 `close(T+N) / close(T) - 1`。这是事后收盘价观察，不是下一日开盘成交的策略回测。
复用 `POST /api/v1/market-data/forward-returns` 批量只读数据库前复权日线，独立于排名缓存，
不写行情、策略快照或 Redis。中美各按交易所日历定位目标日，停牌或目标日缺数不顺延；
A 股使用 pandas-market-calendars 的 SSE 明确休市表，范围截至已收录年份的年末，不外推后续年份。
每个周期独立判断，目标日超出日历范围、未收盘、基准或目标价格无效或成交量为零时显示「—」。Preview 不计算该收益率。

预演详情通过 `/etf-rotation/preview/stocks/{code}?market=CN|US&trade_date=YYYY-MM-DD`
读取单证券完整指标，不再重复下载全市场预演。`/preview/status` 独立读取随 Preview 原子发布的轻量元数据；
视图与原始缓存共享 TTL，旧缓存在下一轮发布前只读兼容。指定日期不匹配返回 404。
