# 后端包指南（`src/finance_analysis/`） <!-- pragma: allowlist secret -->

本文件补充根 `AGENTS.md`，用于修改 Python 主应用。主运行时是 Python 3.13；`qlib_worker/` 不属于本包，也不能作为主应用依赖。

真实时间点统一按 UTC 存储和传输；复用 `core/time.py`。前端负责按右上角菜单所选北京时间或美东时间展示。纯日期和市场日历保持业务语义。

## 分层与依赖方向

推荐调用方向：

```text
interfaces/api + tasks/celery/jobs
                 ↓
       领域 service / pipeline
                 ↓
 database repositories + integrations + llm/notification/reporting
                 ↓
       PostgreSQL / Redis / 外部 API <!-- pragma: allowlist secret -->
```

- `interfaces/` 是传输边界：解析请求、鉴权、选择依赖、序列化响应，不应承载核心计算。
- `tasks/celery/jobs/` 是异步适配层：解析 payload、记录生命周期、调用领域服务。
- 顶层领域包（`quant`、`etf_rotation`、`trend_following`、`market_review`、`portfolio`、`holdings_review`）拥有业务规则。
- `database/repositories/` 封装查询和事务；领域代码不应散落 SQL。
- `integrations/` 封装外部行情；`llm/`、`notification/` 同样是共享基础能力。
- 为避免循环导入和高成本启动，现有代码有意在函数内延迟导入数据库、Provider和任务组件；修改前先确认初始化顺序。

## 启动生命周期

`main.py` 只是兼容 wrapper，实际入口为 `finance_analysis.__main__.main()`： <!-- pragma: allowlist secret -->

1. `load_env()` 从 `ENV_FILE` 或根 `.env` 加载变量，且不覆盖进程已有变量。
2. `ensure_data_directories()` 创建运行目录。
3. 初始化后端日志。
4. Uvicorn 导入 `finance_analysis.interfaces.api.app:app`。 <!-- pragma: allowlist secret -->

`app.py` 的 lifespan 不启动任务调度器。Celery Beat 是唯一周期调度进程。

数据库是惰性初始化的：第一次 `DatabaseManager.get_instance()` 会创建 SQLAlchemy engine，强制连接 session 使用 UTC，执行 `alembic upgrade head`，再创建默认管理员和量化参考数据。它只接受 PostgreSQL URL。 <!-- pragma: allowlist secret -->

注意配置对象通常有 `lru_cache`。测试修改环境变量时，需要清理相关 getter 和 `load_env()`/路径 cache；参考现有 `reset_*`、`cache_clear()` 测试模式。

## API

### 应用装配

- `interfaces/api/app.py`：FastAPI factory、CORS、认证中间件、错误处理和 `GET /status`。
- `interfaces/api/v1/router.py`：统一 `/api/v1` 前缀及 endpoint 注册。
- `interfaces/api/deps.py`：SQLAlchemy Session、`uid`、当前用户和管理员依赖。
- `interfaces/api/v1/schemas/`：Pydantic 请求/响应；新增契约应在这里显式建模。

认证中间件保护全部 `/api/v1/*`，只豁免：

- `/api/v1/auth/lookup`
- `/api/v1/auth/login`
- `/api/v1/auth/status`
- OpenAPI 文档和列出的 health 兼容路径

会话由 `users/auth.py` 解析 JWT Cookie，中间件查询用户并写入 `request.state.uid`。用户级读写使用 `get_effective_uid`/`require_current_user`；管理员操作使用 `require_admin`。不要接受客户端提交的 `uid` 作为数据范围。

### Endpoint 模块

| 模块 | 责任 |
| --- | --- |
| `auth.py` | 登录两阶段流程、状态、资料、密码 |
| `stocks.py` | 证券静态信息、实时 Quote、日线历史和证券主数据搜索 |
| `watch_list.py` | 用户自选股 CRUD |
| `timeline.py` | 宏观与财报事件时间线 |
| `tasks.py` | 代码定义的周期任务、管理员手动运行、任务记录 |
| `quant.py` | 固定市场 Universe 的数据集、模型、信号、组合 |
| `etf_rotation.py` / `trend_following.py` | 领域结果与手动运行 |
| `market_data.py` | Cookie 鉴权的实时行情 WebSocket，以及统一前复权 daily-bars HTTP 查询 |
| `usage.py` | LLM 用量 |
| `celery_demo.py` | Celery 连通性演示，不是业务编排入口 |
| `holdings.py` | DB 持仓买卖/现金、操作记录与日 K 买卖标记 |

REST 修改至少核对 endpoint、schema、前端 `web/src/api/` 与 `tests/test_*_api*.py`。WebSocket/SSE 还要核对 nginx buffering/upgrade 与断开清理。

## 已退役个股分析与共享工具

个股决策仪表盘、`analysis/`、按需单股任务与美股盘前分析定时任务已删除。
旧手动大盘复盘及其文本生成/Prompt、定时美股收盘复盘也已删除。无调用方的 `reporting/runtime.py` 已移除；
双市场持仓复盘继续使用统一 LLMClient。股票历史读取在 `stocks/history.py`，RSI 在
`trend_following/indicators.py`。不得重新引入旧 pipeline 或个股 Prompt。
历史报告及基本面快照表由迁移 `0084_drop_stock_analysis_archive` 删除，不再保留 ORM；已处理/待清理依赖见仓库根 `docs/stock-analysis-removal.md`。

LLM 调用统一进入 `llm/LLMClient`，固定 Codex → API。每次尝试由 `LLM_ATTEMPT_TIMEOUT` 限制，默认300秒；没有整链总预算或后续渠道预留。可重试错误每渠道最多重试三次，退避2/4/8秒；额度/认证失败及单次超时直接切换，清理未确认或程序错误终止。LLM任务无固定Celery时限。每次尝试独立记录diagnostics，最终任务结果和报告展示调用、失败、重试及等待耗时。线程池须复制contextvars以传播耗时collector；详见 `docs/llm.md`。

## 市场数据边界

`integrations/market_data/service.py::MarketDataService` 是业务代码唯一行情门面。

内部结构：

- `models.py`：统一请求、结果、证券、Quote、Bar 和 capability 类型。
- `normalizer.py` / `codes.py`：代码、市场、Provider payload 规范化。
- `registry.py`：Provider + capability 注册。
- `router.py`：按市场/capability 确定性 fallback。
- `validator.py`：结果进入业务层前校验。
- `providers/`：TickFlow、Fuyao、easyquotation（Preview 与 CN 全市场快照 fallback）、yfinance、Longbridge。
  Fuyao 接口、数据语义与缺失能力见 `docs/market-data-providers.md`（仓库根目录）。
- `realtime_state/`：Streamer 写入的 Redis schema 与同步/异步读取。
- `instrument_sync.py`：证券主数据与指数成分同步辅助。

规则：

- 一个批请求不能混合市场。
- 业务标识使用 canonical `ticker.region`，不要依赖裸代码猜市场。
- 日线只接受/返回前复权；`stock_daily` 是持久化权威数据。
- US 日线维护使用 `MarketDataService(daily_sync=True)`：Alpaca SIP `adjustment=all` 优先，yfinance 降级。
  凭据为 `ALPACA_API_KEY` / `ALPACA_SECRET_KEY`；普通查询和实时路由不变。详见 `docs/market-data-providers.md`。
- 股票策略公共指数成分股池复用 `resolve_daily_sync_scope`，按市场筛选有效股票。策略自定义池先批量查 DB，缺失行情由策略通过 `MarketDataService.get_daily_bars()` 路由到 Provider 补取，不向公共池加成员。
- `get_daily_bars()` 查询不写库。只有 `tasks/celery/jobs/market_data_sync` 等维护任务能写日线。
- 个股详情 `/market-data/daily-bars/{symbol}` 在历史日线后按需请求当天报价生成临时日 K，按交易日期去重拼接，只读不落库；不依赖 Streamer 采集池或 Redis 报价是否存在。实时表格／分钟图继续只读 Streamer 缓存。
- `db_only` 只读数据库；`db_first` 本地有任何历史就使用，否则远程；`db_fresh` 比较最新日期并批量补尾部到内存；`remote_only` 绕过 DB。
- Provider 顺序来自 `integrations/market_data/config.py::provider_order()`，不要在调用方硬编码 fallback。
- Query 返回的远程数据是计算期临时数据；需要持久化时必须进入显式同步任务并保留完整失败语义。

## 数据库

### 组织

- `database/base.py`：Declarative Base 和时间规范化。
- `database/models/`：按领域拆分的 ORM。
- `database/repositories/`：按 aggregate 拆分的持久化 API。
- `database/session.py`：engine/session 单例及少量历史兼容方法。
- `database/bootstrap.py`：迁移、默认管理员、量化参考数据。
- `database/seed.py`：参考数据 seed。
- 根 `alembic/`：schema 和数据迁移。

主要持久化 aggregate：

- 用户、自选股、日历、任务。
- `Instrument`、`StockDaily`、`Universe`/`UniverseInclude`/`UniverseMember`。
- LLM 用量；新闻原文、使用关系和判断已由 `0086_retire_news` 删除。
- Quant dataset/model/signal/portfolio。
- ETF Rotation 和 Trend Following 快照。

新查询优先加到对应 repository。跨多写操作使用 `session_scope()` 或明确 commit/rollback；从依赖注入拿到的 Session 由请求结束关闭。所有跨进程时间写 aware UTC。

Alembic：

- 空库由 `alembic/env.py::_bootstrap_empty_database()` 创建当前 metadata 并 stamp 当前唯一 head。
- 非空库执行完整 revision 链；数据迁移仍有意义。
- 历史双 `0041` 分支已在 `0042_merge_reference_heads` 合并。运行 `uv run alembic heads` 核对当前唯一 head。
- 修改 schema 时新建 revision，并补迁移测试；不要修改已发布 revision 或仅修改 baseline。

## Celery 与任务状态

入口和注册：

- `tasks/celery/app.py`：broker/backend、序列化、routes、Beat schedule 和 signal hooks。
- `tasks/celery/jobs/__init__.py`：显式加载的任务包。
- `tasks/celery/schedule/definitions.py`：所有周期定义。
- `tasks/celery/schedule/constants.py`：job id、queue、expires。
- `tasks/lifecycle.py`：TaskRecord 状态与日志生命周期。
- `tasks/service.py`：任务中心查询、Beat 状态、管理员手动运行。

普通队列：

- `celery`：默认任务
- `alerts`：盘中提醒
- `analysis`：分析、回调和研究计算
- `ingestion`：行情/日历/参考数据抓取
- `maintenance`：维护
- `qlib`：只能由隔离 Qlib Worker 消费

任务状态和用户可见结果写 PostgreSQL `task` 表。Redis 的 Celery result 不是任务中心事实源。发布阶段的 signal hook 会创建 pending 记录，worker 侧 tracked task 更新 processing/progress/result/failure；不要绕过两端幂等设计。 <!-- pragma: allowlist secret -->

新增任务检查：

1. `jobs/<name>/tasks.py` 和 package 注册。
2. 稳定 Celery task name 与正确 queue route。
3. on-demand metadata 或 periodic `ScheduledTaskDefinition`。
4. payload 必须 JSON 可序列化，敏感内容不能进入 TaskRecord。
5. 生命周期、重复任务/advisory lock、重试和过期语义。
6. `tests/test_celery_task_structure.py`、`test_celery_schedule.py`、`test_task_lifecycle.py` 等聚焦测试。

## Holdings

`portfolio/` 是 STOCK/ETF 唯一持仓事实源，保留现金、持仓批次、买卖操作和幂等记录。
CN/US Trade Engine 及其任务、API、策略与 LLM 已删除；迁移 `0087_retire_trade_engine` 删除专属状态与历史，
不删除真实持仓或买卖记录。详见 `docs/holdings-portfolio-risk.md`。

## 实时行情 Streamer

`market_stream/` 是独立 asyncio 常驻服务，不在 FastAPI lifespan 中运行。

流程：

1. 获取 Redis leader lock，防止多个实例同时写。
2. 从 PostgreSQL 读取全部用户 CN/HK/US 自选股与未清仓持仓并集；CN 报价每5秒经 MarketDataService 批量扶摇，原生1min独立每15秒新浪→腾讯（每源1QPS，单一fallback），US/HK Longbridge 订阅。 <!-- pragma: allowlist secret -->
3. Longbridge 连接按 symbol generation/connection generation 防旧事件污染。
4. 从 Redis 或 Longbridge 历史预热 1 分钟 Bar；预热期实时事件先缓冲再合并。
5. Quote、确认/预览 K 线、MA 趋势、形态、订阅状态与 heartbeat 写 Redis。
6. API `/market-data/ws` 与 `/market-data/events`（HTTP SSE）约每5秒推送当前用户快照：默认自选股的报价、趋势与形态只读 Redis，缺失不补拉；`scope=holdings&market=CN|US` 独立推送该市场持仓估值。浏览器WS连续两次失败固定回落SSE。

Streamer 不写 `stock_daily`，也不替代日线同步。更改 Redis key/schema 时同时修改 `integrations/market_data/realtime_state/`、API、分析读取和 `tests/market_stream/`；参考 `docs/market-streamer.md`。

## Quant、ETF Rotation 与 Trend Following

### Quant

`quant/` 运行在主应用，负责：

- 从固定 `US`/`CN` Universe 和 PostgreSQL 日线构建 immutable dataset。 <!-- pragma: allowlist secret -->
- 维护 dataset/model run/publication 元数据。
- 计算市场状态及日频流水线所需的临时流动性/风险上下文，不持久化手工特征面板。
- 发布版本化 JSON Qlib 任务。
- 接收结果后做信号融合、最终得分排名、模型目标组合及 PostgreSQL 持久化。 <!-- pragma: allowlist secret -->

Qlib worker 不可访问 PostgreSQL。主 Worker 不同步等待 Qlib，训练通过 link/link_error 回调，日频预测通过单任务 `qlib.daily.predict` 加 finalize/fail 回调。协议改动必须主应用与 `qlib_worker/protocol.py` 同步，并保持 schema version 校验。 <!-- pragma: allowlist secret -->

### ETF Rotation


盘中预演 `run_preview()` 复用同一套计算：T-1 及以前仍走 `db_fresh`，Today 用 realtime overlay，结果写入独立 PostgreSQL 最新 Preview 表，不写 `ETFMarketRotationSnapshot` / `ETFMomentumSnapshot`。CN 对 Universe+benchmark 一次 Tencent `real()`，US 固定 Yahoo 5 分钟 batch 聚合；失败不 fallback。周期任务为 `etf_rotation_preview_cn`（10:00/11:00/13:00/14:00/14:30 Asia/Shanghai）与 `etf_rotation_preview_us`（10:00–15:00 America/New_York，每小时整点），与对应市场 Trend Following Preview 同时触发。API：`GET /api/v1/etf-rotation/preview`。Preview 数据库写入失败必须让 Celery Preview task 失败。

### Trend Following

`trend_following/service.py` 对固定 CN/US Universe 计算特征、排名和纯趋势状态（IDLE / WATCHING / CANDIDATE / TRENDING / WEAKENING / BROKEN），不维护理论持仓或交易动作。所有股票（包括 CN CSI2000）统一 DB-only；仅 benchmark 可用 `db_fresh` 只读补尾部，远程结果不落库。支持从历史快照向后重建，因此变更规则时要考虑旧日期重算和 invalidate 行为。

盘中预演 `run_preview()` 用当日临时日线复用同一套计算，结果写入独立 PostgreSQL 最新 Preview 表，按 market/trend_period 事务替换，不写正式 snapshot。CN 固定 `easyquotation` 腾讯全市场快照，US 固定 Yahoo 5 分钟 batch 聚合；失败不 fallback 到其他 realtime provider。周期任务为 `trend_following_preview_cn`（10:00/11:00/13:00/14:00/14:30 Asia/Shanghai）与 `trend_following_preview_us`（10:00–15:00 America/New_York，每小时整点）。API：`GET /api/v1/trend-following/preview`。

## 报告和通知

- `reporting/` 只保留共享语言配置和 Markdown 图片转换；个股报告渲染器、schema 及 Jinja 模板已删除。
- `notification/` 先将消息写入 `notification`，再按 route 过滤 Telegram 并执行原有去重/冷却；推送状态不入库。
- 通知失败通常应隔离到单渠道，不应抹掉成功分析；保持现有 fail-open/finalize 语义。

## 测试定位

主测试都在根 `tests/`，命名通常直接映射模块：

- API/鉴权：`test_auth_api.py`、`test_*_api*.py`
- 数据库/迁移：`test_*_repository.py`、`test_*_migration.py`
- 行情：`test_market_data_*.py`、`tests/market_stream/`
- Celery：`test_celery_*.py`、`test_task_*.py`
- 策略引擎：`test_quant_*.py`、`test_etf_rotation_*.py`、`test_trend_following_*.py`

运行：

```bash
uv run pytest tests/test_<area>.py -q
uv run ./scripts/ci_gate.sh
```

测试默认离线，只有明确标记 `network` 的用例可访问公网。优先使用 fake repository、fake provider、依赖注入和临时目录；不要通过全局 monkeypatch 把测试连到真实用户数据库。

## 后端改动检查表

1. 入口层是否只处理协议，业务规则是否在所属领域。
2. 用户级数据是否按 `uid` 隔离，管理员权限是否显式。
3. 日线是否仍为前复权，查询是否意外写库。
4. 时间是否 aware UTC，市场日期/时区是否正确。
5. Celery 名称、queue、schedule、TaskRecord 与回调是否一致。
6. Qlib 是否仍隔离于主环境和数据库。
7. 外部服务失败是否有明确 partial/failed/fallback，而非伪造成功数据。
8. schema 变更是否包含 ORM、Alembic 和迁移测试。
9. 聚焦测试与离线门禁是否通过。
10. 新增或修改股票/合约策略时，是否同步维护代码同源的 `metadata`（含 `strategy_key`、研究原型/轮次、节奏、标的池、敞口与简介）及结构化 `rules`（进场/退出/止损/止盈/仓位风控/执行口径/调研适配）。

## U 本位合约

contracts/service.py 在已有 Streamer leader 下订阅公共 USD-M Market WS，Redis 合并 ticker/资金费率/1m/当日预览。contracts/cache.py 提供 Redis 键、分钟窗口及只读快照，供 API、指标、策略和提醒共用。
初次/重连/断档 REST 补最近 1440 根连续分钟线，明确 WS 闭合标志。contracts/daily_sync.py 由 Celery contract_daily_sync
每天 UTC 00:30 执行，缺历史全量补齐，仅写闭合日线，独立 advisory lock；Streamer 不写数据库日线。数据库 futures_contract、futures_daily_bar 与股票表隔离。
/api/v1/crypto/contracts 及 WS/SSE 只读 DB/Redis，管理员可搜索、增删共享标的（新增校验交易所合约类型）。`futures_contract.underlying_symbol`
记录锚定代码，迁移0101回填既有标的；新增由交易所目录推断，快照/搜索/添加/WS/SSE 同源输出。
详见 docs/contracts.md。

## A 股行业强度

`industry_strength/` 通过 `MarketDataService` 读取扶摇指数及现有股票日线，独立保存
`industry_strength_snapshot`；正式任务同事务整表替换 `industry_strength_constituent` 最新成分。
成分 HTTP 只读该表，Trend Rank 批量读取最新 CN 正式快照并物化（可空），历史补算不覆盖最新成分。
三个扶摇能力仅支持 CN；指数无股票复权语义，使用 `IndexDailyBar`。
正式任务和 Preview 共用计算流程：目录与成分由 `industry_reference_sync` 周日10:00原子同步后批量读 DB；
行业指数历史请求 API。个股历史批量读 DB，仅缺目标交易日时 API 只读补取（正式当日、Preview 昨日），
不因更早缺日重新请求，不写 `stock_daily`，不修改 ETF Universe。Preview 复用扶摇全市场分页行情，跳过名称/类型查询。
Fuyao 定向报价和日线批量复用 DB Instrument 类型，未知类型不访问远程 search。
`/stocks/{code}/classification` 的 `memberships.industries` 只读周同步 reference，不依赖正式快照。
盘中任务 `industry_strength_preview_cn` 在 10:00/11:05/13:05/14:00/14:30 Asia/Shanghai 触发，11 点和 13 点两轮与趋势预演错开五分钟，午休不运行。
正式 Breadth 仅当日收盘计算，不做当前成分历史回填。配置、状态和覆盖规则见 `docs/industry-strength.md`。

## 龙虎榜资金流向

`dragon_tiger_flow/` 使用 CN `dragon_tiger_board` 新能力，完整来源不复用旧基本面代码列表缓存。
`dragon_tiger_flow_batch` 每日一个原子代次，日记录保存概念观测，窗口只读派生；新旧来源不混合。
机构用 `org_net_value`，游资股票级值与游资席位明细分开，禁止重复累计。详见 `../../docs/dragon-tiger-flow.md`。

龙虎榜v2按采集时Instrument成员过滤：丢弃空thscode、表外证券和11/12债券代码段（含可转债），不补造代码，三类榜单一致。
原始计数先校验，排除数量独立审计；旧版本快照由显式补数重建，GET不重算。

趋势跟踪完整策略支持10/20/40日，默认10日；任务计算三套结果，快照、状态历史与缓存按`trend_period`隔离。60日仅保留历史、不再计算；0090迁移保留已有数据并扩展10日约束。指标周期映射见`docs/trend-periods.md`（仓库根）。共振/信号中心读取10/20/40；行业/盘中确认/持仓复盘按原20→10读取；市场结构只读日线与ETF，不读取Trend快照。


## 财报后首日股价验证

`earnings_outlook_review` 每天纽约23:30只读目标日及前一交易日DB前复权日线，
不调用LLM、不取实际EPS/营收或外部日历。首日涨跌相对昨收，预测命中相对冻结参考价；
原预测缺项不阻断股价更新。旧actual记录按price_v1重算，GET只读投影且不展示实际财报比较。

## 双市场持仓复盘

`holdings_review/` 的CN/US任务按用户读取真实Portfolio，每天收盘前50分钟生成一次结构化复盘。
保留原CN job id并改14:10，新增US15:10/提前收盘12:10；旧未接入持仓的A股报告pipeline已移除。
只读精简Preview，过期/跨日不回退正式结果；K线与持仓输入冻结在`holdings_review`表（0088）。
LLM允许web_search，但只能建议已有position；BUY为加仓，数量不执行。个人结果与notification原子保存。
默认GET本人今日/上一交易日，只读历史，禁止历史日期套用当前行情生成报告。详见根目录`docs/holdings-review.md`。

## Prediction Markets

`prediction_markets/` 只读已有证券名称/代码后访问官方 public-search，结果短Redis缓存。无Polymarket业务表、定时任务、管理写接口或LLM。详情/历史仍只读上游，见 `../../docs/prediction-markets.md`。

日内期权面板虚拟交易：`intraday_options/scheduler.py` 在独立 Trader 每 5 秒用有界线程池（默认 6 workers）运行，
动态读取 `us_nasdaq100` 成分股 + `SPY/QQQ` 基准并按日批量加载严格因果 14 日 ATR/昨收上下文，每轮共享一次只读 peer 快照；
`intraday_simulation_*` 为独立共享研究表，事务锁与唯一约束防重入，不关联 portfolio。开仓/平仓事件在事务提交后由独立有界通知线程池经 `NotificationService` 写入全局 `notification`
并推送 Telegram（fail-open、不阻塞行情与交易状态机）。首次确认／入场依据冻结，停机恢复补记估算退出，
正常与估算分开统计。WS/SSE `scope=intraday-options&delta=true` 每连接维护基线和序号，首次/重连/换交易日或版本全量，
其余仅传变化字段和新增事件，无变化发轻量快照心跳；兼容旧客户端及REST全量契约，不改变底层交易计算。
详见 `docs/intraday-options.md` 与 `docs/intraday-starts.md`（仓库根）。

## Independent Trader

`trader/` 是独立 asyncio 常驻服务，使用 `lock:trader:leader` 与 `rt:trader:heartbeat`，与 Streamer 生命周期分离。
仅 Trader 启动日内期权、Demo 与 Live 账户协程；Streamer 仍维护行情观察池和通用指标。
日内策略每5秒批量读取 Redis 报价和闭合分钟 revision，增量刷新本地缓存，每60秒完整核对；不共享 Python 对象。
升级时先优雅停止旧 Trader/Streamer，旧版本 Streamer 持有 leader 且未标记 `trading_owner=trader` 时 Trader 等待。
详见 `docs/trader.md`。

## Binance Demo Paper Trade

`integrations/crypto/binance_demo.py` 固定 Demo 域名及签名，不复用公开行情 client，不重试写操作。
`paper_trade/` 在独立 Trader leader 下同步账户、普通和 Algo 订单、成交、流水并写入 `paper_exchange_record` / `paper_account_snapshot`。
迁移 `0113_contract_risk_state` 已删除旧单合约 `paper_strategy` / `paper_intent` 表与历史持仓保护逻辑（若旧表存在记录，迁移自动关闭 `paper_trade_control` 并置 `contract_risk_state('paper', liquidating=True)` 交由 Trader 强制清仓）。
单向持仓；策略计算使用 Redis 闭合分钟线，Paper 与 Live 共用 `crypto_strategy/execution.py` 与 `crypto_strategy/risk.py`（空仓开启校验、既有清仓恢复；开平仓及止损跟随同一策略模型）。
`paper_trade/strategies/fa_core_multiscale.py` 提供相关性波段的多尺度信号，以及其他预设复用的行情处理与 ATR 棘轮。
`/api/v1/crypto/paper-trade` 全部管理员权限，GET 只读；管理员可控制自动交易、杠杆与一键平仓。
详见 `docs/binance-paper-trade.md`。

## Binance Live Trade

Live 使用独立签名 client。Trader leader 通过 `crypto_strategy/execution.py` 与 `crypto_strategy/risk.py` 对 Paper/Live 使用同一组合执行与模型止损规则，
以已确认的成交核对持仓，按环境控制自动委托。管理员在各自账户页可开关自动交易、切换杠杆模式，并在固定模式确认策略池的统一杠杆，也可通过当前环境的 `POST /close-all` 确认整账户市价平仓。接口仅记录请求并关闭自动交易，Trader 在新快照上撤销全部 USDT 永续挂单和条件单，平掉全部持仓（含手动仓），核对空仓后才能切换。
见 `docs/binance-live-trade.md`。

## 合约策略声明池与杠杆

每套策略在 `crypto_strategy/catalog.py` 声明有序的 `declared_symbols`。所有成员必须登记于 `futures_contract`，同时覆盖已有库迁移与空库种子，供 Streamer 采集 1min K 和 daily sync 采集闭合日 K。策略只在自己的声明池评分及选仓；加密仅头部币，全部策略排除杠杆或反向 ETF。
Paper 与 Live 模式独立。固定模式手动统一调整 1–10×，灵活模式按策略逐合约决定 1–20×，持仓中可直接调整。双引擎与 M02 在决策时重估，名义偏差达到 15% 才调整数量。海龟和 TradFi 在入场时定档，海龟加仓沿用原杠杆。调整须经持久化 LEVERAGE 指令与交易所账户确认；清仓和未决指令期间禁止切换模式。调低倍数前保证金不足时先减仓，再核对杠杆。全平和反手的平仓腿优先执行。AD402、T11、M01、Y107 入场定档，灵活保证金上限依次为 74%、78%、76%、76%，毛敞口上限依次为 3.8×、2.8×、4.6×、3.6×。账户硬上限 6×。
策略卡片与详情展示声明池、固定 1× 和灵活年化及最大回撤、平均及最高杠杆、历史最大回撤、Sharpe / Calmar 和 3/5/10 日尾窗收益与最大回撤及滚动统计。

## 2026-12-29 因子与绩效

因子库 CN、US、PERP 的 round 文件由 scripts/export_factors.py 校验并导出。绩效用 contract 标识合约，按 Factor.strategies 反查构成，回测仅读 scripts/export_performance.py 生成的 CSV。研究成交与当前规则的差异见 docs/stock-strategies.md。R3_11 由 stock_strategies/orthogonal.py 计算，复用日线同步股票池，单仓、无 ETF。变更须用 scripts/orthogonal_replay.py 对照冻结成交和每日权益。美股四套与合约五套保持不变。保留历史策略定义及成交，公开目录只读活跃项。
