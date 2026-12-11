# U 本位永续合约行情

合约分钟 K 线使用开盘时间。时间轴、悬浮提示、预测和行情指标都跟随前端右上角的北京时间／美东时间选择；日线的交易日期及交易所分桶仍按 Binance 的 UTC 日界。

页面 /crypto/contracts：共享的 Binance USDT 结算永续合约（PERPETUAL / TRADIFI_PERPETUAL）观察列表，已登录用户可查看，管理员可查询交易所目录、增删标的。
不支持现货、币本位、交割合约、交易下单、信号或预测。合约列表支持逐行展开、全部展开与全部收起。表头周期与其他标的表格联动，默认展示近 24 小时原生分钟线，日 K 展示已收盘历史与当日预览，5/15 分钟和小时按原生分钟线聚合，周/月/年按 UTC 日线聚合，历史缺口留空。合约列在横向滚动时固定，分类紧随名称。点击合约名称打开合约详情，通过「锚定标的」进入证券详情，不改变展开状态。管理员在列表标题旁通过「添加合约」搜索并连续添加，行末操作菜单中的「删除」经确认后移除标的及日线。展开区展示报价、均线及最新 K 线 OHLC；均线按对应周期已结束且连续的 K 线计算，数据不足留空，分钟结构复用日内期权规则，日线蜡烛形态标注在图上。

## 持久化与采集

- 迁移 0096_contract_market 删除旧 BTC 策略 state/snapshot 表及专属任务记录。原策略任务、页面、首页概览和 BTC 现货预测后台采集退役。迁移不可逆，回滚需迁移前备份。
- futures_contract 存共享标的、分类及 `underlying_symbol`；0096 初始化 19 个标的，0116 按 2026-12-11 的 [Binance USD-M 目录](https://fapi.binance.com/fapi/v1/exchangeInfo) 补入 158 个美股、43 个美股 ETF 的 USDT 永续合约。空库合计 220 个，其中 212 个锚定美股或美股 ETF。已有库保留同名记录的分类、锚定代码和历史。清单只在迁移或建库时写入，之后管理员可继续增删。
- 迁移 `0101_contract_underlying` 按已有合约代码、分类回填锚定标的，保留原列表及全部日线。空库 bootstrap 同样回填。新合约以交易所 `baseAsset` / `underlyingType` 为准（缺 baseAsset 时使用去除 USDT 后缀的合约代码），不信任客户端填写的锚定标的。
- `NVDAUSDT → NVDA.US`、`SOXLUSDT → SOXL.US` 等美股/ETF 复用完整现货证券详情；`BTCUSDT → BTC.CRYPTO` 等加密货币暂只展示行情与历史 K 线空态。商品、韩股、无法确认可用现货证券代码的交易所别名以 `.OTHER` 标识并同样展示空态，不调用股票行情或研究接口，也不把永续合约价格当成现货价格。既有分类推断不能确认时使用空态；后续可在数据库修正锚定代码。
- futures_daily_bar 存 UTC 已闭合日线（原生未复权），主键为合约与开盘毫秒时间戳。首次向前读取约五年，后续补齐到最近日；移除合约同时级联删除日线。
- 既有 Streamer leader 使用 Binance USD-M 公共 WS `wss://fstream.binance.com/market/stream` 订阅共享列表的 ticker、markPrice@1s、kline_1m、kline_1d（仅当日预览）。每秒合并推送写 Redis；不再周期 REST 拉取报价或写入 DB 日线。每条连接最多 32 个标的，同一标的的四类行情使用同一连接。动态增删标的重建订阅；异常/24 小时连接关闭时退避重连。
- Redis 保持原键：报价 60 秒 TTL；近 1440 个自然分钟的窗口（24 小时 TTL，读取时裁剪）；当日预览 180 秒 TTL。资金费率不能延长过期报价。首次订阅、重连检查完整连续分钟网格；不足时 REST 从最早缺口补齐，运行中每分钟检查缺口，完整时不调用 REST。WS 的闭合标志优先，未收到闭合确认的历史分钟不能用于策略；缺失不补零。窗口含当前形成中的一分钟。
- 日线每日 UTC 00:30（北京时间/新加坡时间 08:30）由 Celery Beat `contract_daily_sync` 投递 ingestion 队列，支持任务中心手动运行。日线在 UTC 00:00 闭合；同步仅取已闭合至少 30 分钟的日 K。按交易所 onboardDate 与最近 1825 个自然日确定历史范围；历史完整则仅补目标日，缺失任意历史日期则分页全量重新同步，源数据缺损不覆盖原记录。每标的独立核对，失败可重试，已成功标的保持幂等；独立任务锁防并发。新标的会在下一次定时/手动日线任务初始化。
- 公共 REST 保留 /fapi/v1/exchangeInfo、/fapi/v1/time、/fapi/v1/klines，用于目录、时间校准及历史补齐。可设置 BINANCE_FUTURES_REST_BASE_URL，默认 https://fapi.binance.com；无 API key。默认标的未上市、停牌或交易所不可用时保留列表，显示暂无行情。
- 接口中的 24h 成交额单位为 USDT，涨跌幅为百分数，资金费率为原始比例。

## API

| 方法 | 路径（/api/v1/crypto） | 用途 |
| --- | --- | --- |
| GET | /contracts | DB 标的与 Redis 行情快照 |
| GET | /contracts/search?q= | 交易所正在交易的 USDT 本位永续搜索 |
| POST | /contracts | 管理员添加标的 |
| DELETE | /contracts/{symbol} | 管理员移除标的 |
| GET | /contracts/{symbol}/bars?interval=1d 或 1m | 只读单标的 DB 日线或 Redis 分钟线。传 `include_current=true` 时，分钟图保留缓存中等待收盘确认的实际 OHLC，日线附带有效的 UTC 当日预览。分钟图按交易所标记更新，面板均线仅计入已收盘数据 |
| WS | /contracts/ws?symbol= | 共享行情与选中合约 K 线快照 |
| GET SSE | /contracts/events?symbol= | 同结构回退数据流 |

GET 快照、搜索、添加响应及 WS/SSE 的合约项均包含 `underlying_symbol`（无法解析时为 null）。

本站后端 WS 每 5 秒推送最新快照（上游 Binance WS 缓存每秒合并更新）；interval 参数选择 1d 或 1m，避免重复传送非当前周期的 K 线；连续两次失败后使用 SSE，断开自动重连。前端不连接 Binance。

官方 WS 路由与迁移规范：[Binance USD-M WebSocket Market Streams](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect)。

合约短线机会和当前状态取跨 UTC 零点的滚动闭合分钟线，复用日内期权的 5/15/30/60 分钟趋势评分与已确认形态识别。报价、分钟线延迟或连接断开时，页面隐藏当前机会。Streamer 在闭合分钟变更及历史补齐时计算分析摘要。六种形态的确认与首次延伸继续更新按标的开启的跟踪状态。每刻钟统一推送所有开启标的的趋势与行情表指标，行情表同时显示假定持仓的方向、参考价、保护位及上次失效原因。详见[滚动机会推送](intraday-options.md#滚动机会推送)。
列表的「趋势持续」统计分钟收盘价连续位于滚动均线上方或下方的根数。「最近形态」沿用自选股的分钟形态规则、质量分与排序。两列取 UTC 当日最后一段连续的已闭合分钟线，跨日或缺口后重新积累样本。

页面的列表订阅携带 `delta=true`。展开行只在视口附近按标的拉取 K 线，分钟图每 5 秒更新，日图每分钟更新；移出后停止轮询。每次连接先接收完整基线，随后按连续 revision 合并字段变化；滚动分钟按 timestamp 匹配，仅传删除、新增和修订。无变化发送空操作，断线后重新建立基线。

## 五分钟结构与流动性

列表的比较时点 T 为最近已结束的 UTC 五分钟边界。1h 指标使用跨日滚动窗口 [T−60m, T)。各资金类指标来自 USD-M 原生 5m 数据。接口、权限及时间定义见 [Binance Market Data](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)。

| 字段 | 来源与单位 | 与 T 的关系 |
| --- | --- | --- |
| `metrics.accounts` | globalLongShortAccountRatio，全市场净多 / 净空账户数（倍），同时保留多空账户占比 | T 期末采样 |
| `metrics.top_accounts` | topLongShortAccountRatio，保证金余额前 20% 用户的账户数比、账户占比 | T 期末采样 |
| `metrics.top_positions` | topLongShortPositionRatio，同一群体的净多 / 净空仓位规模（倍），longAccount / shortAccount 存为持仓占比 | T 期末采样 |
| `metrics.oi`、`oi_change` | openInterestHist 的 quantity 为合约标的数量，usdt 为名义价值；1h 变化率为 quantity(T) / quantity(T−60m) − 1 | 两个精确端点 |
| `metrics.taker`、`buy_share` | takerlongshortRatio，buy / sell 为同单位主动成交量，ratio 为原接口买卖倍数；1h 占比为十二桶买量之和 / 十二桶买卖总量 | 原生 timestamp 是桶起点，归一边界加 5m |
| `metrics.price_change`、历史 `price` | 已闭合成交价 1m K 组成的 5m 开收边界，保留来源。1h 使用末收 / 首开 − 1 | 完整窗口60分钟；缺桶时按最新连续5分钟桶计算，表格注明实际覆盖分钟 |
| `mark` | 市场流 markPriceUpdate 的 p / i / r / T / E，分别为标记价、指数价、资金费率、下次结算、事件时间。basis 为 p / i − 1 | 与 ticker 分开缓存，各 60 秒 |
| `book` | 每 5 秒批量读取 bookTicker 的 bidPrice / askPrice，spread_bps 为价差除以买卖中点再乘 10000 | time 为撮合时间，60 秒有效 |
| `/depth` | 展开期间向 FA 续租，同一标的的所有用户共用 Streamer 的 limit=10 深度快照。bids / asks 各自累加价格 × 数量（USDT），分别附实际档数 | T 为交易所快照时间，15 秒有效 |

历史每条记录的 `timestamp` 是归一后的 UTC 毫秒边界，各组的 `source_time` 是币安原始时间。账户占比、偏离率、1h 变化及主动买入占比均为小数比率，前端乘 100 显示百分数；原有 `quote.change_pct` 已是百分数。历史副图的主动买入占比使用各自 5 分钟桶。零分母、缺桶、缺基准、形成中 K、缺权限按字段显示空值。列表 `metrics.status` 分组记录本次采集结果（ok / partial / missing / unauthorized / rate_limited / unavailable）。BTC 等常规标的与有交易时段的 TradFi 合约使用相同窗口。

### 后台同步与迁移

1. 在业务库执行 `uv run alembic upgrade head`。迁移 `0103_futures_metric_sample` 新增以 (symbol, period, timestamp) 为主键的表。移除观察标的停止采集，已入库统计历史继续可查。
2. 在 Streamer 的服务端环境配置可选 `BINANCE_FUTURES_MARKET_DATA_KEY` 后重启相应服务。大户两项按官方 MARKET_DATA 权限发送 X-MBX-APIKEY，仅限 HTTPS 的 fapi.binance.com；缺少专用 Key 时其余指标继续采集。
3. 按常规流程更新 Server、Streamer 和 Web。单个当选 Streamer 优先同步最新一小时，各来源按缺口写入。随后向过去分页查找最近 30 天内的可用样本，按来源保存 Redis 游标；游标丢失从近端重查，数据库 upsert 保留其他成功来源。历史 K 按需补相应原生分钟。每页最多 240 个五分钟边界，统计 API 每秒最多两次（官方 IP 限制 1000 次 / 5 分钟）；遇 429 / 418 按 Retry-After 暂停。最新截面缺数在本窗口内重试，历史完成后每日重新查缺。

### Agent 历史查询

使用已登录 FA 会话。start / end 均为包含端点的 UTC 毫秒值，最多 31 天；limit 为 1–500，结果按时间升序。

```http
GET /api/v1/crypto/contracts/BTCUSDT/metrics?start=1795672800000&end=1795676400000&limit=12
```

若 `next_start` 非空，下一页将 start 设为该值并沿用 end。空页返回 `items: []` 与 `next_start: null`。每行包含 symbol、period、timestamp、price、oi、taker 及三组多空结构，缺失组为 null。列表 GET 和 WS/SSE 的 metrics 为当前边界摘要，list_metrics 单独提供四列各自最近一次可计算的值与统计截止时间。应更新时间为该列统计截止时间加 5 分钟。应更新后 1 分钟内照常显示，超过 1 分钟保留数值并标注「数据延迟」，超过 15 分钟或无可用样本显示横杠，历史副图在展开后选择指标时读取最近 24 小时。

### 验证记录（2026-11-26）

- 离线 pytest 使用固定跨 UTC 午夜窗口，100→103、1000→1080、主动买卖总量 650/350、账户占比 60%/40% 分别得到 +3%、+8%、65%、1.50 倍。另覆盖缺桶、零成交、仅名义价值上涨、旧缓存、权限缺失、限流、乱序行情、游标重试和历史分页。
- Vue/Vitest 与 Playwright Chromium 使用模拟 FA 接口，覆盖面板、订阅回退、增量清空、普通用户和管理员的展开、标的跳转、懒加载历史及行情格式。
- 独立临时 PostgreSQL 16、Redis 7 和真实 Binance 公共 REST 联调，BTCUSDT 在 2026-11-26 07:00 UTC 截面的 13 条边界记录成功落库，读取得到 1h 价格 −0.43196%、OI 数量 −0.10048%、主动买入占比 43.22033%、账户多空比 2.5423。同次核验了 BBO 及双边各 10 档深度名义额。真实市场 WS 的 markPriceUpdate 经 ContractCollector.flush 写入 Redis，包含标记价、指数价、资金费率和下次结算时间。
- 大户两项的带 Key 成功路径通过模拟 HTTP 检查请求头与目标主机；真实采集联调使用无专用 Key 配置，验证局部降级。30 天全观察池回填的恢复行为以分页用例验证。

| 本地验证 | 结果 |
| --- | --- |
| `uv run pytest tests/contracts -q` | 40 项通过 |
| `uv run ./scripts/ci_gate.sh` | 语法、flake8、确定性检查与后端离线门禁通过 |
| Web `pnpm test` | 164 个文件，1115 项通过 |
| Web `pnpm exec playwright test contracts.spec.ts` | Chromium 两个页面用例通过 |
| Web `pnpm run build`、`pnpm run lint` | 构建通过；lint 无错误，测试组件定义有两个既有警告 |
| PostgreSQL 16 | 验证空库建表和已有 0102 版本标记升级到 0103 |


## 关注与分钟预测

关注按登录账户保存，已关注的合约置顶，两组内默认按 24 小时成交额降序排列。点击关注列表头可切换成交额排序方向，点击其他表头按相应字段在组内排序。列表的第一列「关注」和第二列「合约」在横向滚动时固定于左侧。合约详情中的 Kronos 开关由管理员维护，全站共享。
配置 `KRONOS_URL` 后，Streamer leader 从已启用合约的 Redis 缓存读取最近 15–240 根连续、已确认分钟线，
以 UTC 自然分钟推理未来 60 步。缺口截断输入，最新闭合分钟缺失时跳过。非连续交易合约的预测时间轴按自然分钟延伸。
合约预测独立于锚定股票，股票交易时段与收盘试算仅适用于股票。

### 合约策略模拟

FA 相关性波段策略在每个决策点读取此前连续 1,440 根闭合分钟线。Streamer 将行情列表窗口之前的 4 根闭合分钟线存入 Redis 的 `minute-prefix`，与 `minute` 同批更新，供 Simulation、Paper 和 Live 在整点后 15–180 秒内取齐滚动 24 小时。缺分钟时该合约等待下一次有效评分，已有持仓继续按有效报价执行保护。

登录用户可在「加密货币 → 策略模拟」查看三个独立账户，三套预设全部供 Demo / Live 选择。页面展示各账户的持仓和最近 20 笔交易。Trader 获得 leader 后全天每 5 秒批量读取共享合约池最新报价、盘口、统计摘要与闭合 1min K（模拟按小时缓存已收盘日线，UTC 首小时每 5 分钟刷新），在独立事务中推进各预设。

每个账户从 1,000 USDT 空仓开始，按预设目标权重和当轮报价成交。波段和海龟模拟账本按零手续费、滑点与资金费记账；双引擎计入手续费、滑点和历史资金费。账户权益为初始权益加已实现与全部在途持仓浮动盈亏。行情超过 15 秒或来自未来时保留最后估值，分钟线不完整时仍可用新报价退出。停机期间不补成交。迁移 `0105_crypto_simulation` 持久化决策游标、账户和交易。只读入口为 `GET /api/v1/crypto/simulation`。

触及组合亏损上限后，缺报价的持仓保留待清仓状态，取得有效报价时继续平仓。有未平模拟仓的共享合约返回 HTTP 409，平仓后可删除。

相关性波段与海龟策略来自 2026-11-30 合约研究。按 FA19 的 333 个对齐日收益计算，波段与海龟的相关系数为 0.558，波段与 80/20 混合策略为 0.984。海龟在四币近五年样本的净年化为 44.41%，最大回撤达 40.09%。迁移 `0107_simulation_signal_state` 将决策所需的账户状态与持仓变更一起提交。

- **FA 相关性波段**（`fa_corr_swing_12h_1x`，研究 M02）。UTC 00:00、12:00 收盘后按 FA 多尺度趋势、回踩/突破、主动买盘和资金费选最多四个合约。同类最多两个，包装合约降权。同向入选者保留数量，新仓按风险分配剩余额度，单席最多 42%，组合入场名义最多 1×。组合采用最近 14 天有符号小时收益，上一时点 EWMA 波动标准化，权重覆盖至少 70% 且至少 96 小时有效时，将实测方差与固定相关性先验按 60:40 混合。价格来自已存 5 分钟价格桶的整点收盘，读取额外 7 天预热。风险目标 40%，从账户峰值回撤超过 4% 时减仓位预算；止损后冷却 6 小时。
- **海龟边界金字塔**（`turtle_border_pyramid_1x`，研究 B2）。每根有成交的已闭合分钟线检查原生合约，计算此前完整 UTC 日的 20 日高低、20 日 Wilder ATR（N）、5 日与 15 日趋势。两个趋势同向且收盘进入距离边界 0.5N 的范围时，以分钟结束后的新报价试仓。每次顺向再走 0.5N 可加一个单元，含首次最多三个，每个单元按权益的 0.75% 风险和 2N 距离计算，单合约最高 35%、组合最高 1×。保护取成交价外 2N 与反向 10 日通道中较紧者，仅收紧。缺新日线时暂停开仓、加仓，已有保护价继续有效。分钟游标、边界方向、最后加仓价与单元数可跨重启延续。
- **FA 正交双引擎**（`fa_dual_alpha_beta_1x`，研究 S1）。14 个原生合约由 8 小时 Alpha 和 12 小时 Beta 各分配一半资金，合并为单向净仓。

波段和海龟的 2026 FA19 研究净年化 / 最大回撤分别为 133.10% / 11.39% 与 56.20% / 21.29%。研究按 10 万 USDT、历史资金费、单边 5bp 手续费、2bp 滑点和 5% 分钟成交额上限计算。前向波段采用 FA 现行分钟／日线多尺度特征和行情摘要替代离线因子矩阵，两个模拟账户均以可用新报价成交并检查保护，页面权益从实际启动时间累计。[研究结果与回测源码](https://data.ahri.cool/research/2026-11-30-futures-review-opt/)

迁移 `0115_retire_fa_presets` 清理核心精选、核心进取、顺势突破 1h 的模拟账户、交易、选择历史、执行记录和模拟成交提醒。原先选用退役策略的 Paper / Live 账户关闭自动交易，选择置空。交易所持仓、保护单与成交记录由账户保留，已发出的未决委托继续按原客户端 ID 核对至终态。管理员可在交易所处理剩余持仓和挂单，账户空仓且核对完成后可选择在用策略。

### SOXLUSDT 开盘锚定动量 / 微旗形突破

`soxl_us_open_micro_flag_1x` 在纽约证券交易所正盘使用 SOXLUSDT 合约分钟线。09:30 起前 12 分钟的净涨跌幅绝对值须达到 1.5%，净位移除以累计绝对位移须达到 0.45，收盘在当日 VWAP 顺势一侧，逆向跳空最多 0.5%。从 09:43 的分钟线开始累计逆向实体，至少两根回踩后，顺向实体收盘突破前三根高点或低点且守住 VWAP 时，在下一分钟首个新报价按权益 1× 入场。逆向穿越 VWAP 超过 0.5% 或错过首次突破即放弃。开仓截止 11:00，每个正盘交易日最多一笔。

历史上下文在后台用公共合约分钟线聚合最近 15 个已完成的纽约正盘。以前 14 次真实波幅的均值除以上一正盘收盘价计算 ATR 比率。缺少必要分钟时等待历史补全。有完整分钟记录但收市分钟零成交时，昨收取该正盘最后一根有成交分钟的收盘价。脉冲期要求连续 12 根有成交分钟，之后跳过合法零量分钟，突破仍需前三个连续分钟有成交。成交额优先取 Binance 的 turnover，缺失时按典型价乘成交量估算。09:30 单侧影线脱离实体超过开盘价 8% 时，仅修剪该侧影线。

初始止损距为 1.2 倍 ATR 比率，封顶 4%。入场后完整闭合分钟的有利极值达到 0.5 / 1.2 倍 ATR 时分别锁定 0.08 / 0.60 倍 ATR。每根分钟先检查原止损，再升档；5 秒行情轮询也检查当前保护价。若在分钟中途入场，仅累计成交后观察到的报价极值，在该分钟结束时结算锁盈。纽约收盘前 10 分钟清仓，半日市对应 12:50。缺报价时立即发布空仓目标，模拟账本等待可成交报价补记退出。Paper 与 Live 消费同一模拟目标与保护价，交易所保护单换单保留 0.15% 标记价安全距离。实际成交受报价、精度与可用保证金约束；当交易所保证金杠杆为 1× 时，手续费可能令满额委托因保证金不足被拒。

离线复核使用按 UTC 毫秒时间升序的 SOXLUSDT JSONL，每行含 `timestamp, open, high, low, close, volume, closed`，可含 `turnover`。文件需包含预热所需的正盘分钟。执行下列命令可输出逐笔交易、仓位与保护价变化、毛收益和扣除指定单边费用后的复合收益。

```bash
uv run python -m finance_analysis.crypto_strategy.soxl_backtest soxl_minutes.jsonl --fee-bps 4
```
