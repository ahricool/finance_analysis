# 股票 Market Data Provider

外部 Provider 有 `akshare_ths`、`akshare_cninfo`、 `alpaca`、`tickflow`、`yfinance`、`longbridge`、`fuyao`、
`easyquotation`、`sina_minute`、`sina_intraday` 与 `tencent_intraday`。`ProviderRegistry.names()` 返回外部列表；数据库和 Streamer Redis
读取器是内部来源，`names(include_internal=True)` 可用于检查完整路由。

`USIndexConstituentProvider` 是独立 Reference Data Source，不属于 Market Data Provider，
不注册到 ProviderRegistry，也不参与日线、Quote 或分钟 fallback。S&P 500 / S&P MidCap 400 / Nasdaq-100
当前成分继续通过 Wikipedia 同步；四个 CN 指数 Universe 恢复通过 AkShare
`index_stock_cons_csindex` 同步（000300 / 000905 / 000852 / 932000）。
`AkShareIndexConstituentProvider` 同样仅属于 Reference Data Source，不加入行情 registry
或 fallback。AkShare 及其传递依赖为此恢复，不恢复其旧行情/基本面实现。
ReferenceDataSyncService 独立路由这两类来源。请求失败或返回空成员时记录该 Universe
同步失败，不执行 replacement，保留数据库已有成员。

## 股票主营业务

任务中心「股票主营业务同步」对应 `business_profile_sync`，通过 ingestion 队列与独立互斥锁执行。
每 10 分钟检查到期的在市股票，单次最多处理 CN 120、US 100、HK 25 只。先处理持仓、自选、最近正式 10 日趋势前 50 和证券池成员。
成功后 30 天刷新，未取到数据时保留旧值，次日重试。超出本批预算的证券留到下一批。
同花顺和巨潮资讯读取主营业务，长桥指定中文公司概况，Yahoo 降级使用英文简介。保留简短描述，过长时显示省略号。
简介、来源及 UTC 时间保存在 `instrument.metadata.business_profile`，下次检查时间为 `business_next_check`。

详情顶部、按需展开的股票 K 线通过 `GET /api/v1/stocks/business-profiles` 按完整代码批量只读查询，
每批最多 100 个重复的 `codes` 参数。没有简介时隐藏，不向外部 Provider 发请求。

## 路由顺序

以 `integrations/market_data/config.py` 为事实源：

| Capability | CN | US | HK |
| --- | --- | --- | --- |
| BUSINESS_PROFILE | akshare_ths → akshare_cninfo | longbridge → yfinance | longbridge → yfinance |
| DAILY_BARS | tickflow → fuyao → yfinance | yfinance → tickflow | longbridge → yfinance |
| MINUTE_BARS | streaming → sina_intraday → tencent_intraday | streaming → longbridge → yfinance | streaming → longbridge |
| REALTIME_QUOTES | fuyao → streaming → longbridge | longbridge → streaming → yfinance | streaming → longbridge → yfinance |
| LATEST_MARKET_SNAPSHOT | fuyao → easyquotation（腾讯） | yfinance Screener | — |
| MARKET_INDICES | fuyao | longbridge → yfinance | longbridge → yfinance |
| MARKET_STATS / SECTOR_RANKINGS | fuyao | — | — |
| INSTRUMENT_INFO | database → tickflow → longbridge → fuyao → yfinance | database → tickflow → longbridge → yfinance | database → tickflow → longbridge → yfinance |

实时 Quote 按上表优先级路由；日线和分钟线保持各自独立的顺序。
个股详情今日临时日 K 单独取报价，CN 依次使用扶摇和 Longbridge，US 依次使用
yfinance 和 Longbridge。交易日期以请求开始时为准，报价必须属于该交易日且不早于常规开盘。
每个来源以收到本次报价的时间校验，报价时间领先超过 5 秒时尝试下一来源。

easyquotation 用于 Tencent CN Trend Following / ETF Rotation Preview，
并作为 CN 全市场快照的备用来源；不参与逐股 Quote、指数或板块排行 fallback。
TickFlow → Longbridge 的证券主数据同步顺序不变。

美股 Screener 快照按 ticker 稳定排序完整分页，支持市值门槛，保留名称、市值、涨跌幅与行情时间；
ETF/OTC 不参与热力图。腾讯快照的总市值/流通市值转换为元。新 `stock_classifications:US`
能力通过 Yahoo 行业筛选批量读取分类，仅由周维护任务写 `instrument.metadata.classification`；
15分钟热力图刷新只读这些分类。详见 `docs/market-heatmap.md`。

## Alpaca 美股日线同步

显式日线维护任务使用 `MarketDataService(daily_sync=True)`，US 的 `remote_only`
调用按配置 `US_DAILY_SYNC_PROVIDERS` 选择 **alpaca → yfinance**。这条同步链不再用
TickFlow 补缺口；上表普通行情查询的路由不变。Alpaca 只注册 `DAILY_BARS`，不用于
Quote、分钟线、盘中预演或 Longbridge Streamer。

在 `.env` 或进程环境中配置 `ALPACA_API_KEY` 和 `ALPACA_SECRET_KEY`；均按现有
配置加载并隐藏于配置 repr。开发/生产 Compose 已挂载 `.env`，无需增加容器配置。
新配置在 Worker 重启后生效；缺少任一凭据会跳过 Alpaca 网络请求并降级。

调用官方 `https://data.alpaca.markets/v2/stocks/bars`，每批最多100个 symbols，
每页最多10000条，完整追踪 `next_page_token`。批次复用已有10秒节流，分页串行，
连接复用、每个请求超时20秒；HTTP错误交给 yfinance 降级，401/403 不再重复请求后续批次。
使用 `feed=sip` 获取全市场成交量，固定 `timeframe=1Day, adjustment=all`。
结束时间取纽约交易日结束与当前时间减16分钟的较早者，避免免费账户的近期 SIP 限制。

`NVDA.US → NVDA`，`BRK.B.US → BRK.B`；返回时间先转换到 `America/New_York`
再取交易日期，日线 `bar_time=None`。OHLC 为 USD 前复权价，拆股成交量由上游调整，
单位为股。成交额上游未直接提供，保持 `amount=None`，不以调整后 VWAP 乘成交量伪造。
`all` 包含拆股、分红和分拆调整；不会自行再次计算复权因子。

空数据、不支持的代码、错误 OHLCV、缺失交易日（首条历史以前允许 IPO 空窗）或请求失败
均按 symbol 降级。分页失败丢弃该批不完整响应，再从 yfinance 拉整个窗口；其他成功批保留。
Router 不拼接两家 Provider 的单个股票日线，避免混用复权基准。恢复的首选源错误写入
`fallback_reasons`；最终下载仍有错误则保留 `request_errors`，阻止不完整全量响应覆盖旧库。
现有复权比例变化检测与自动全量刷新仍生效。
全量响应非空时，替换和日期核对在同一事务内完成。请求起始日以来任一已有日期缺失时，
回滚整只证券的替换并报告失败。上市前、原本没有记录的停牌日不要求补齐。
例行同步收到无错误的空响应会保留旧库，目标日缺失仍触发延迟重试。
若增量同步检测到复权比例变化并自动升级为全量，空响应会保留旧库并报告失败，
即使旧库已有目标日。缺少目标日时，延迟重试继续请求完整窗口并执行同一检查。

输出仍为 `BatchBarResult / MarketBar`，由现有同步服务写 `stock_daily`，
不新增表或迁移。任务日志含 provider、请求/成功/失败/缺失/fallback 数量与耗时；
任务结果的 `fallback_count` / `fallback_symbols` 仅统计首选源失败、后续源成功且已成功保存的标的；
两家都失败或最终结果仍不完整不计入成功降级。Provider 调用日志以 `fallback_pending_count`
表示待降级数；失败原因仍保留在 `fallback_reasons`。`elapsed_seconds` 记录同步耗时。
401 分类为凭据错误；403 按响应区分凭据错误、SIP 权限不足，无法明确识别时标为访问拒绝，
提示检查凭据及行情权限。日志保留分类和 HTTP 状态，不输出响应原文或凭据。

官方契约：[Historical bars](https://docs.alpaca.markets/us/reference/stockbars)、
[Market Data FAQ](https://docs.alpaca.markets/us/docs/market-data-faq)。离线测试：
`uv run pytest tests/test_alpaca_provider.py tests/test_market_data_service.py -q`。

## Fuyao 接入

设置 `FUYAO_API_KEY`，请求超时由 `FUYAO_TIMEOUT_SECONDS` 控制（默认 10 秒）。
密钥只放在请求头，不写日志、报告或仓库。未配置时返回明确失败，Router 按已有语义
fallback / fail-open；HTTP 错误和业务信封错误均检查。所有扶摇 API 统一经
`FuyaoProvider._get()` 请求：连接错误、超时、HTTP 408/429/5xx 与业务码 4001 按 2、4、8 秒指数退避，
最多重试 3 次（含首次共 4 次），其他错误不重试。每次重试重新计算请求时间预算；
预算不足以完成等待并发起请求时直接结束。快照重试耗尽或其他失败后由 Router
切换 easyquotation，日志记录失败原因与 fallback 来源。

业务调用继续经过 `MarketDataService`。Provider 内部将数据转换为现有 canonical
models，价格为 CNY 元、成交量为股、涨跌幅为百分数值、时间为 aware UTC。
明确的交易所后缀必须保留：`000001.SH` 与 `000001.SZ` 是不同标的。

官方契约：[聚合文档](https://fuyao.aicubes.cn/llms-full.txt)。以下为接入路径：

| 数据 | Fuyao REST 路径（省略 `/api`） |
| --- | --- |
| 股票日线 / 快照 | `/a-share/prices/historical`、`/a-share/prices/snapshot` |
| 指数日线 / 六大指数快照 | `/a-share-index/prices/historical`、`/a-share-index/prices/snapshot` |
| ETF 前复权日线 / 快照 | `/fund/market/historical`、`/fund/market/snapshot` |
| 标的信息 / 目录 | `/meta/tickers/search`、`/meta/tickers/list` |
| 板块排行 | `/a-share-index/catalog/ths-index-list` + 指数快照 |
| 市场统计 | 股票全市场分页快照 + `/a-share/special-data/limit-up-pool`、`limit-down-pool` |
| CN 指数成分 | `/a-share-index/constituents/ths-stock-list` |
| 财务三表 | `/a-share/financials/income-statements`、`balance-sheets`、`cash-flow-statements` |
| 财务指标 / 估值 | `/a-share/financials/indicators`、`/a-share/valuations/snapshot` |
| 分红与复权事件 | `/a-share/corporate-actions/adjustment-factors` |
| 龙虎榜 | `/a-share/special-data/dragon-tiger-list` |

股票日线显式请求 `adjust=forward`；ETF 专用接口固定前复权，但响应 `adjust=null`；
指数没有复权事件，保持价格原值。标的类型由 Fuyao 目录确认，不靠代码猜接口。
股票/指数历史按最多 10 年、ETF 按最多 5 年拆窗；失败不把局部历史标为完整成功。
只有显式维护任务写数据库，查询不写库。

全市场快照按目录 offset 分页；缺页、重复或目录规模变化不能成为完整市场统计。
无价格且无成交活动的记录（例如停牌、尚未交易）列为 missing，排除于涨跌/平盘统计；
不将缺失补零。成交额缺失时总成交额为 null。涨跌停池使用快照交易日，接口失败不
伪造零涨跌停。行业与概念指数统一按涨跌幅排序，不将涨跌幅解释为资金流。

基本面保留 revenue、净利润/归母净利润、同比、ROE、毛利率、经营现金流、报表日期，
以及 PE TTM/MRQ、PB MRQ、PS TTM、PCF TTM。三表按报告期对齐；
`report_date` 为报告期末，`announcement_date` 为披露日，不使用披露季度查询指标。
估值缺失保留 null，负数不取绝对值；流水线传入已取得的实时 Quote，沿用其 PE/PB，
不在受预算限制的基本面阶段重复启动无法限制 deadline 的 SDK Quote 链。
分红只统计已发生的税前现金分红，保留每股金额、除息日、TTM 金额及事件数；
未提供的登记日、公告日不补造。龙虎榜按现有回看天数请求交易日数据，
单日失败保留其他日期并标记 partial。

基本面入口用 monotonic deadline 限制请求调度，依次获取三表、指标、估值、分红，
再执行龙虎榜与板块排行。所有 Fuyao 请求共享剩余预算；不足 0.8 秒时不再启动请求，
否则 HTTP 四阶段 timeout 各不超过剩余时间的四分之一（最低启动值为每阶段 0.2 秒）。
这是同步协作式 deadline，不启动超时后继续运行的后台线程；HTTP 阶段超时并非操作系统
硬中断，DNS/持续分块响应仍受传输层语义约束。已成功数据保留，未执行块标记
`skipped_budget`；普通行情仍使用配置的默认 10 秒 timeout。

市场级缓存为进程内缓存，按 API 凭据与 transport 隔离，跨 Provider/Service 实例共享：

- `dragon_tiger:latest` 和 `dragon_tiger:{trade_date}`：最近 7 天 TTL 600 秒，
  更早日期 TTL 21600 秒；最新响应也填充对应日期缓存。
- `sector_rankings:CN`：完整 canonical 排行 TTL 300 秒，返回独立副本。
- 缓存最多 512 项，过期清理；单锁合并并发 cache miss，市场级加载最多一个并发，
  等锁消耗同一预算。失败不写入缓存，不清除其他日期已成功的数据。

冷缓存单股完整请求量为 `6 + D + 2 + ceil(S / 100)`（不含原重复 Quote 链），
其中 D 是实际回看交易日数，S 是板块指数数量。暖缓存后市场级请求为零，
单股最多保留 6 个财务/估值/分红请求；预算不足时更少。例如 D=20、板块快照
7–10 批时，从 35–38 次降至最多 6 次，另外省去重复 Quote 请求。首次冷加载
仍有原有数据量，不能将暖缓存收益理解为每次都只需 6 次。

Router 拒绝带 `failed_symbols[market]` 的全市场 Snapshot，即使其中 data 非空；
有后续 Provider 则 fallback，无后续 Provider 则返回无 data 的市场级失败。
单个 symbol 校验失败仍允许其余有效 Quote 返回。

已取消的个股板块反查不再生成字段或发起调用。收盘前复盘依赖该反查的候选链路
同步清理，维持当前实际的空候选结果；报告字段与 prompt 不变。

## 因来源收敛取消的能力

- CN 1min：默认 Streamer 缓存 → 新浪免费原生分钟 → 腾讯 m1；Streamer 绕过自身缓存，直接使用新浪 → 腾讯。Fuyao 仅提供报价，不再拟合分钟 K。既有 `sina_minute` 5min 保持独立。见 [cn-minute-sources.md](cn-minute-sources.md)。
- 业绩预告、业绩快报、机构持仓变化、十大股东持仓变化。
- 筹码分布、个股所属行业/概念板块反查。
- 个股和板块主力资金流：官方页面明确尚未开放外部调用。
- 原国内来源提供的 HK/US 专项 fallback，仅移除对应节点，保留其余顺序。

报告 schema、数据库 schema、策略计算、Preview 专用数据链、财经日历及
Streamer Redis schema 不变。可选基本面模块返回 failed / not_supported / partial，
不阻断股票分析。

## 开发验证与待观察事项

2026-09-16 开发验证：股票/ETF 日线、股票快照、六大指数、三表、财务指标、估值、
分红事件、行业/概念排行和涨跌停池均有成功响应。沪深300、中证500、中证1000
成分分别返回 300/500/1000 条；`932000.SH` 请求返回业务错误码 `1002`
（`Unknown thscode: 932000.SH`），不是返回 1002 条成分。目录搜索 `932000` 为空，
搜索“中证2000”仅返回 ETF。该成分接口官方仅声明 `thscode` 参数，无分页参数；
实测增加 `limit/offset` 或 `page/size` 后仍返回相同错误，未取得任何有效成分数据。
因此四个 CN Universe 已恢复原 AkShare 成分来源；失败或空结果仍保留已有成员。
2026-09-17 通过恢复后的适配器实际请求，四个指数分别返回 300 / 500 / 1000 / 2000 条，
canonical code 去重后数量相同。AkShare 依赖的 openpyxl/xlrd 用于上游成分文件读取，
与已删除的用户股票列表导入功能无关。

财务指标实测使用 `calculate_operating_income_yoy_growth_ratio` 和
`calculate_parent_holder_net_profit_yoy_growth_ratio`；适配器同时识别文档中公布的
同比 ID。后者为归母净利润同比，与报告的 `net_profit_parent` 配对。需关注官方
字段契约更新、缺失率、数据就绪时间、停牌记录、分页期间的跨时点偏差，以及
跨 Provider 前复权基准、复权事件后历史重算的一致性。此次不据此变更源优先级。

离线契约测试在 `tests/test_fuyao_provider.py`。真实接口检查只在开发时显式执行，
默认测试不依赖网络或密钥。

### 腾讯预演请求重试

easyquotation 的每个 HTTP GET 批次遇到连接错误或超时时，最多额外重试 3 次，
分别等待 2 秒、4 秒、8 秒；每次请求保持 30 秒超时。仅重试失败批次，不重新执行整轮
预演计算。HTTP 408/429/5xx 同样重试；证书错误、其他 HTTP 错误和数据解析错误不重试。重试耗尽后
保持原有失败传播与预演状态处理，不增加 Celery 自动重试或其他行情源降级。

### 统一外部请求重试

`core/retry.py` 提供同步/异步的请求边界重试：首次调用后最多追加 3 次，
退避固定为 2、4、8 秒；失败耗尽保持调用方原来的错误/降级语义。
覆盖腾讯、扶摇、Alpaca、Yahoo、TickFlow、AkShare/Sina、指数成分、
Longbridge 行情/日历，以及 Binance REST。HTTP 连接/读取错误、超时、
408/429/5xx 可重试；鉴权、参数、证书和数据解析错误通常不重试。
SDK 通过异常类型和有限网络错误标记识别临时失败；TickFlow 与 LiteLLM 内置请求重试关闭，避免叠加；SDK 自身协议重连不属于应用层请求计数。
Yahoo 吞掉错误的批请求以返回的失败/缺失标的重试，保留已成功标的，默认最多 3 次；
`MARKET_DATA_YFINANCE_MAX_RETRIES` 可下调但不能超过 3。日线原有的数据补缺逻辑继续保留。
扶摇每次重试重新检查剩余总预算，预算不足则立即终止。
现有定时任务的数据就绪重试、日线补缺和 Streamer 长连接重连仍是独立业务机制。
浏览器 Binance REST 同样最多重试 3 次（2/4/8 秒），切换周期或卸载时取消请求及退避等待。
Telegram（文本、纯文本降级、图片）使用相同请求策略；发送超时后重试可能重复送达，
因为上游可能已接收请求但响应丢失。LLM 使用同样退避并保留统一调用/JSON 校验总预算，
LiteLLM 内部重试仍关闭。

## 龙虎榜完整榜单能力

`MarketDataService.get_dragon_tiger_board(trade_date, board_type)` 注册为 CN `dragon_tiger_board`，
读取扶摇 `all/org/hot_money` 并校验日期、类型、数量、金额及唯一粒度；不复用或覆盖
基本面 `dragon_tiger:*` 的仅代码缓存。完整每日来源由显式领域任务持久化。
游资分组是有限明细，顶层 count 不能用作明细条数；机构净额与普通 net_value 不同。
来源实测、口径及边界见 [龙虎榜资金流向](dragon-tiger-flow.md)。
