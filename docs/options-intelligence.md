# Options Intelligence

独立美股低频期权研究模块，入口 `/research/options-intelligence`，现有股票详情弹窗新增「期权」Tab。
不预测股价、不下单，不改股票日线维护或财经事件边界。

## 启用与运行

沿用 Python/SQLAlchemy/Alembic、现有 FastAPI 与 Celery Worker/Beat，无新运行服务或 SDK。

```bash
uv run alembic upgrade head
# 使用原有部署流程启动/重启 server、普通 worker、beat、web
```

迁移 `0070_options_intelligence` 接在 `0069_earnings_outlook` 后，创建：

- `option_contract`：OCC 唯一合约身份、标的、类型、到期日、strike、multiplier。
- `option_quote_snapshot`：每股票/30分钟桶的正式盘后来源隔离链批次；原始标准化数据只保存一次，包含报价时间、成交时间、OI 日期与来源。
- `option_daily_metrics`：每股票/交易日首个有效盘后结果，不由后来发布的 OI 或补充扫描覆盖。
- `option_anomaly_event`：每日股票/合约/事件/来源/feed唯一；初始证据不可变，最新证据和关键变化分开。
- `option_analysis`：关联快照的结构化 LLM 解释、prompt、原始结果与模型，每快照一次。

扫描范围为数据库 `Universe.key=us_nasdaq100` 中当前有效的 Nasdaq-100 股票成分股，加全部用户的美股自选股，规范代码后去重。成分股复用证券主数据维护，不在扫描中联网同步。
读扫描页只显示 Nasdaq-100 与**当前用户自己的**美股自选范围，不泄漏其他用户的监控成员关系。默认六标的与持仓补充池已移除。
历史列表按当前可见范围过滤，未重建历史成分；按所选日期精确查正式结果，缺日不回退旧日期。
详情为共享市场研究事实；普通用户可显式刷新单只美股，管理员可以运行全范围扫描。
首次安装无数据时为空态；点击「刷新期权链」提交 Celery 任务，页面跟踪任务状态后读取已存数据。
需要实际运行 Worker，不在 HTTP GET 中抓取或写入市场数据。

配置位于 `options_intelligence/config.py`，数值初始规则可用同名 `OPTIONS_*` 环境变量覆盖，常用值见 `.env.example`。
默认排除0DTE、90D以上、行权价/现价范围0.7–1.3之外、已知非100股合约和调整OCC根代码。未知乘数可展示报价，标记未确认，不计算权利金。到期日选择优先保留30D两侧及近7/60D，再填充最近到期日。合约预算在选中期限间轮流分配，各期限优先保留同strike ATM Call/Put双边及OTM样本（有Delta时优先近25Δ），避免近月挤掉远期。Yahoo请求期限数不增加；两来源分别遵守期限数和最多2500份合约限制，覆盖记录保存实际期限、双边数量与截断情况。
比率、活动与异常仅代表筛选后的链，不代表整个期权市场；覆盖范围随每次快照保存。
请求顺序执行，加跨任务 PostgreSQL session advisory mutex，避免盘中、盘后与手动扫描同时抓取。
Redis缓存整批源观察900秒，读取缓存保留原始观察时间，缓存故障允许直接读取来源。

## 数据与来源优先级

业务通过 `MarketDataService.get_option_chain` 进入 `integrations/options`，不自行选择股票Provider。
简单Provider协议支持注入离线fake，不增加通用Provider框架。

1. **yfinance优先**：复用已有 symbol 映射、yfinance依赖与公共重试。通过 `Ticker.options` / `option_chain` 读取到期日、Call/Put、OCC、strike、bid/ask、last、lastTradeDate、volume、OI、IV、underlying。
2. **Alpaca回退缺失能力/失败**：复用已有 `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` 与 HTTP错误分类。Market Data `GET /v1beta1/options/snapshots/{underlying}` 明确发送 `feed`，完整分页读取报价/可见最优size、成交及返回时可用的IV/Greeks/dailyBar。
3. 合约/OI来自 **Trading API只读** `GET /v2/options/contracts`，不是 Market Data端点。显式到期日边界覆盖默认近周末限制；保存 `open_interest_date`，读取 `multiplier`/`size`。

同一合约不同来源保留不同观察，前端可切来源，绝不字段拼接。Volume/OI、ATM IV优先Yahoo；标准30D IV、近ATM Put IV与每个7/30/60D Skew分别按该能力的可用性回退。Yahoo只有短期限IV不能挡住Alpaca有效30D数据，最近到期日缺Delta时选择容忍区间内真正可用的同到期IV+Delta。
实时可成交风险与流动性异常事件只用有真实时间且新鲜的非Indicative独立报价。页面的 Liquidity Risk 是采集时点的研究代理，允许有效的未知报价时间/Indicative，以及属于该交易日的收盘报价；始终低可信度，不声称实时NBBO。已知属于其他交易日或未来的报价不评分；同合约只选一份完整来源评分（新鲜真实优先），不双重计数。OI确认只用同来源有日期的相邻交易日数据。
Yahoo缺少有效标的现价时，通过注入现有股票行情门面的报价方法取得独立现价及时间，再进行Alpaca筛选；不创建递归的期权门面调用。首次缺价但稍后补价时重新筛选。始终缺价且合约超限时明确报告无法筛选，不按最低strike截断；未超限的原始链可以展示，但ATM、Moneyness等相关指标为N/A。独立现价另存来源限制与时间，不借标的价格伪造缺失Greeks。

Yahoo不提供可靠bid/ask时间、IV时间或OI日期；lastTradeDate不是quote时间。
Yahoo报价和OI可以展示，但实时流动性评分、主动方向、OI次日确认不能据此构造。
Yahoo仅在lastTradeDate的纽约日期与扫描交易日一致时推定Volume日期，保留 `volume_session_inferred` 限制。未知日期或其他交易日成交量不参与当日活动评分；Alpaca未成交合约可能保留前一交易日dailyBar，原始数据仍展示。
Alpaca快照IV时间没有独立字段，也不会用quote时间伪装IV时间；同时刻检查能排除已知报价不同步，但无法证明IV计算时刻，证据等级限制保留。

官方资料：[Option chain](https://docs.alpaca.markets/us/reference/optionchain)、[Contracts](https://docs.alpaca.markets/us/reference/get-options-contracts)、[Options data SDK](https://alpaca.markets/sdks/python/api_reference/data/option/historical.html)。
Indicative报价经过修改、成交延迟，不能称作真实NBBO或真实主动买卖。

### 初始实现的实际检查（2026-10-08）

开发机真实Yahoo AAPL链读取成功，两到期日样本123个合约。
从用户指定部署目录安全读取Alpaca凭据，只读检查返回：

- 合约查询200，包含明确OI日期与multiplier。
- Indicative snapshot 200，包含latestQuote/latestTrade/dailyBar/minuteBar/prevDailyBar；抽样没有IV或Greeks。
- OPRA snapshot 403，因此不启用OPRA逐笔方向能力。
- 历史OPRA trades检查400、历史quotes探测404，未确认可用历史报价端点/权限，不据此宣称已实现Trade/Quote匹配。

双来源归一化和指标引擎也用真实AAPL数据执行。部分Yahoo合约返回零Bid/Ask、零OI与占位IV，因此不构造有效ATM IV或流动性结论；IV默认有效范围为1%–500%，可配置，零/零报价对应IV不参与波动率指标。相关N/A是实际数据限制，不是模拟零分。
最终四到期日检查保留Yahoo285条、Alpaca348条来源观察、279条带日期OI，源错误为空。492条Volume属于目标交易日，其他旧日期或未知日期不用于当日评分。检出6个规则异常，Unusual Activity初始规则分100、证据C，Bearish Demand/Liquidity Risk/30D IV/25Δ Skew不可评分或不可计算；不能将此初始分当作历史异常分位数。这个检查只验证外部读取及指标引擎，没有写入部署数据库。

没有保存或打印凭据。凭据需要继续配置在正常运行进程的环境中，本模块不硬编码读取部署机 `.env`。
OPRA缺失不阻塞Yahoo主链。未来获得权限时可设置 `OPTIONS_FEED=opra` 使用真实快照；此版本仍不启用逐笔主动买卖。

## 指标

- Spread = `(ask-bid)/((ask+bid)/2)`；负数、零ask、crossed、非有限/缺失报价不可用。零bid单独提示。
- Quote Freshness：真实quote timestamp距计算时间≤300秒；未知、未来或过期不参与实时可成交风险/异常。GET保留采集时点的研究评分和报价状态，不用打开页面时的时钟重新覆盖快照。
- 可见size只描述最优报价可见数量，不是完整订单簿。
- Volume/OI：达到默认volume≥100、OI≥100才用于评分/异常，避免小分母。
- Premium估算 = `mid × volume × multiplier`，明确标为估算，不是真实成交权利金，latest trade不能代替全日VWAP。
- 若真实OPRA快照提供**同交易日**dailyBar VWAP和volume，可计算实际报告聚合权利金 `VWAP × volume × multiplier`，不据此推断主动方向。没有则N/A。
- 异常Volume历史按相同标的、Put/Call、DTE分桶、Moneyness分桶、来源/feed和采样时段比较；不按固定strike。至少20个**不同历史交易日**才给历史分位数，midrank处理相同值。
- Put/Call Volume与OI按1–7/8–21/22–45/46–90D分别展示。Volume仅使用同来源/feed、有效非负值且日期为当前交易日的合约，排除旧日期、未知日期及重复样本，个别无效合约不使整组比率失效。无有效Put、无有效Call或Call分母零时为N/A；coverage记录双边有效数量、比例与排除的重复数，部分覆盖的可用比率明确降低可信度及证据等级。OI仍要求双边字段完整。
- 25Δ Skew = `IV(25Δ Put)-IV(25Δ Call)`：同到期/同来源/feed，有效Delta包围目标才插值，不能外推或跨来源拼接；已知时间差≤120秒。展示7/30/60D目标及实际可用期限，选近期限有容忍界限；缺Delta不由strike伪造。
- Skew Change仅与同来源、**同实际到期日**先前观察比较，避免换月跳变。
- ATM IV：同strike近ATM Call/Put均值；标准30D在两侧期限之间以总方差线性插值，再除以30D并开方。无包围期限不伪装30D。
- IV Percentile：同来源/同采样时段标准30D历史≥20日才计算，保留样本数。
- RV：20个完整、精确交易日对数收益的样本标准差×√252。IV/RV使用一致无量纲年化率；IV到期时间ACT/365，不将日历日当作交易日。
- Term Structure按实际期限选择完整的同来源计算结果，Yahoo有效ATM IV优先，缺失时回退Alpaca；独立Provider期限数据保留在coverage。标准30D按同一能力优先级选择，有效插值两端必须同来源/feed，其支撑期限在曲线中展示并记录实际来源。倒挂事件只比较同来源/feed的有效期限，不跨来源比较近远月。
- Expected Move优先新鲜同strikeATM Straddle Mid，否则明确模型 `spot × IV × √(DTE/365)`。保留方法与实际期限；不附带预测保证或置信度概率。
  新鲜真实ATM Call/Put报价足以计算Straddle Mid，不依赖Provider另行返回IV。

## 三个评分、等级与事件

三个0–100评分独立，不生成总分，不等价于股价下跌概率。

- Bearish Demand：可用Put/Call Volume、相似DTE/Moneyness Put IV、25Δ Skew的历史分位数，Skew变化、Put权利金估算活跃度及发布后的OI佐证。预热期间允许绝对规则：22–45D当日双边有效成交总量≥`min_volume`时，Put/Call比率÷`OPTIONS_PUT_CALL_DEMAND_REFERENCE`×50（默认比率1对应50）；有效Skew的正值÷`skew_alert`×`activity_rule_level`。封顶100，无相应证据仍N/A。历史分位数足够时优先采用；绝对规则参与的评分明确low，不伪造历史。按可用独立分量归一权重。
- Unusual Activity：同类Volume历史分位数、满足绝对门槛的Volume/OI、权利金估算分位数、OI佐证及同类型多合约共同出现。历史不足时仅有明确门槛的绝对证据可给初始规则分，否则N/A。
- Liquidity Risk：观察报价研究代理，使用价差、当日volume、OI、最优size的可用分量，不把报价年龄当作历史流动性风险。实时合约 `risk` 另含时效且要求新鲜真实报价，`observed_risk` 为研究代理。Spread容忍值随权利金、DTE、Moneyness变化；极低权利金、深价外、近到期、零bid单独提示。初始规则尚未按标的历史流动性校准，可信度low。

方法、证据数量、方向、confidence、evidence_grade分开存储。
A要求有效OPRA、明确IV时间与充足历史；当前Alpaca快照不提供IV时间，不能自动获得A。
B是有效日度链和足够历史但无可靠逐笔方向；C覆盖预热、Indicative相关证据及关键缺失。
选用某项Indicative Skew/IV时，相应事件证据C；不把另一个来源的历史基线转借给它。

事件支持 PUT_VOLUME_SPIKE、CALL_VOLUME_SPIKE、VOLUME_OI_ANOMALY、LARGE_PREMIUM_ACTIVITY（可能为估算）、BEARISH_SKEW_SPIKE、IV_SPIKE、IV_TERM_INVERSION、LIQUIDITY_DRY_UP、WIDE_BID_ASK_SPREAD、OI_BUILDUP_CONFIRMED。
每日来源+feed维度唯一约束防重复，初始证据不可改，原值、严重程度、参考基线、证据等级等关键变化单独保留（最多48个）；仍有效的事件更新最新证据时间。
OI有明确日期、同来源且相邻有效交易日才比较；变化于网络完成/计算时才可知。
更新被验证交易日相关事件的validation，不修改原始评分/发生时间；无增长也保存验证结果。OI增长不证明看空或实时开仓。

事后评价在GET中批量只读股票DB前复权日线：以首次可知时间`occurred_at`后的首个有效NYSE开盘为基准。交易日盘前使用当天开盘，盘中/盘后使用下一交易日，周末/假期使用下个有效交易日；真实日历处理夏令时及提前收盘。计算1/3/5D收益、前5D最大不利low变化、后续20D RV及其变化、SPY/QQQ同步基准。
使用交易日历精确对齐，缺日不顺延；原始信号永远不接收这些事后结果。

## 扫描时的内存占用

- Alpaca 按页处理。合约目录仅保留乘数、规模、OI 和 OI 日期。目录分页失败时丢弃不完整信息。行情页逐页转为观察对象，同一合约以最后一条为准。目录和行情各自的分页读取上限为 `max_contracts × 4`，末页也受限制。超过上限时沿用分页不完整的降级处理。
- 实现波动率只读取最近 21 个已收盘交易日的前复权日线，缺日不顺延。
- 盘中预演从正式日度基线读取 IV、Skew 和 Put IV 所需的 7 个字段。成交量不与正式全天样本比较。盘后计算仍读取合约历史以建立成交量分布。
- 只有当期存在日期和数值均可用的 OI 时才查询近 7 个自然日的正式基线。数据库按目标 OI 日期筛选，逐批返回合约、来源、行情类型、日期和 OI。按合约、来源、行情类型和上一交易日匹配，保留最新基线中的第一条匹配记录，缺值不向更早记录回退。
- 回归测试见 `tests/options_intelligence/test_scan_memory.py`，覆盖逐股释放、失败检查点、历史投影与 OI 匹配。生产峰值还受行情响应大小、同进程其他任务和虚拟机剩余内存影响。

## 调度与API

`options_intelligence_intraday`：纽约时区工作日09:30、11:30、13:30、15:30每2小时触发；执行时严格检查真实NYSE开闭市，过滤假期、盘前与提前收盘后的时段。盘中成交活跃异常（Put/Call 成交异常、成交量/OI 异常、大额权利金估算）仍计算并展示在 Preview 中，不生成站内消息或发送 Telegram 告警，不调用 LLM。批量扫描与单股预演刷新均遵循此规则。
`options_intelligence_daily`：纽约14:00/17:00检查，收盘至少30分钟后执行；14:00覆盖13:00提前收盘，17:00覆盖常规16:00收盘。日度基线每交易日只保存一次，后来OI仍可更新独立事件验证；全范围正式扫描结束后汇总当日有效快照交由 LLM 生成盘后日报并通过 `NotificationService` 发送 `report` 通知（LLM 未配置或失败时回退确定性规则摘要）。单股显式 LLM 解释只读已存快照，不抢占期权链采集互斥锁。
复用ingestion队列与TaskRecord生命周期，不创建新的Worker。

`intraday` 写独立 PostgreSQL 最新 Preview 表，摘要与详情按股拆分，在纽约午夜过期，GET拒绝旧日期。
全范围扫描先清空上一轮预演。每只股票处理完成后独立提交摘要、合约详情与事件，随后释放本股明细。任务只保留逐股状态和失败原因，收尾不再重新写入全量合约。单股刷新只替换该股。采集失败时删除该股旧详情并保留失败原因，数据库写入失败则任务失败。详见 [Preview 存储](preview-storage.md)。
`daily` 写 PostgreSQL，并使用现有独立日度基线；同一标的/交易日的首个基线不覆盖。禁止将收盘前缓存链转成正式日度数据，也禁止仓储保存非daily结果。历史盘中记录不删除，但正式GET通过日度基线关联读取，避免与旧盘中链混合。读取历史评分不随当前时间重新判过期。
盘中成交累计不能与正式全天成交直接比较，所以preview历史成交分位数仍为N/A；可用绝对规则照常计算。IV/Skew可对比先前正式收盘观察，显式标记`volatility_comparison=prior_daily_closes`并保持看跌评分低可信度，`volume_history_days`单独报告。
管理员可从期权情报页「盘中预演」手动触发同一个定时任务（通过任务中心提交，立即生成待执行记录），也可直接在任务中心手动运行；仍受真实交易时段、互斥锁及预演时限约束。前端扫描页和股票期权Tab都有「盘中预演 / 正式收盘」与正式日期选择，列表打开详情继承当前模式/日期。预演缺失独立显示空态，不回退正式结果。正式LLM解读可指定所选日期；preview不自动写LLM/异常事件表。
规则版本 `options-v2` 从新扫描起生效，已有正式评分保留，不自动重写历史。

| API | 行为 |
| --- | --- |
| GET `/api/v1/options-intelligence` | `view=official|preview`；`trade_date=YYYY-MM-DD`选择精确正式日期；返回available_dates与摘要 |
| GET `/api/v1/options-intelligence/{symbol}` | 同样支持view/trade_date；返回对应链、指标、截至日期的日度历史、事件与事后评价、LLM历史；history_limit≤120 |
| POST `/api/v1/options-intelligence/{symbol}/refresh` | 显式异步单股刷新，body可选view；仅符合所选模式的时段可执行，返回task_id |
| POST `/api/v1/options-intelligence/{symbol}/explain` | 已有正式快照的用户主动LLM解释，可选trade_date |
| POST `/api/v1/options-intelligence/run` | 管理员异步扫描，body可选symbol和view |

GET不拉远程行情；按view只读PostgreSQL独立预演或正式结果。所有接口受既有Cookie/JWT会话保护，手动任务归属当前uid，可在任务中心跟踪。

LLM沿用LLMClient，仅显式请求或配置自动重要异常时调用，自动解释按快照所属交易日每标的最多一次，下一交易日盘前普通刷新会被拒绝，不补写或重新解释上一交易日。
提供已算分数、来源、异常合约、IV/Skew、DB近期价格与财经日历。
解释投影保留证券级及合约级events的触发值/reference和时间；期限倒挂携带相关前后期限、DTE和IV。
仅发送异常相关合约，按事件严重度排列，不以成交量前12名过滤风险；去除完全相同记录和同一时点的重复触发值，保留来源/时点冲突。来源与限制共用定义，不恢复整条普通期权链。解释所选历史快照时，日历可知时间与日线截止均限制在快照计算时点，不能借用后续事实。
不启用通用Web Search：仓库现有信息边界只允许earnings_outlook做联网研究例外。
2026-10-09 Review只读抽取生产AAPL既有日度链1770条观察，在开发环境纯计算重放（未写生产数据）。零历史样本下v2得到Bearish Demand 24.6、Liquidity Risk 50.2，均为low；历史分位数仍不可用。旧前端同时有IV与Skew图时，在离线浏览器mock中1.5秒内高度从140px增长到700px；v2用固定224px父容器和绝对定位图表阻断百分比高度/自动resize反馈。

结构化解释包含关注原因、可能催化剂、保护需求与方向证据区分、其他解释、数据限制与交易风险。
LLM失败不撤销已成功存储的期权数据。

## 验证与边界

```bash
uv run pytest tests/options_intelligence tests/test_celery_schedule.py tests/test_celery_task_structure.py tests/test_task_advisory_lock.py -q
cd web
pnpm exec vitest run src/components/options-intelligence/__tests__ src/api/__tests__/optionsIntelligence.test.ts src/config/__tests__/mainNav.test.ts
pnpm run build
FA_WEB_SMOKE_BACKEND_CMD='uv run uvicorn finance_analysis.interfaces.api.app:app --host 127.0.0.1 --port 8000' pnpm exec playwright test options-intelligence.spec.ts
```

离线单测覆盖公式、无效/旧报价、极小OI、来源归一化与回退、历史预热、次日OI不污染原始信号、事件去重、迁移上下行、API权限/异步归属和事后交易日对齐。
前端冒烟测试使用明确mock，验证应用路由、详情Tab、空值、模式继承、指标hint、连续resize周期图表尺寸稳定及390/768/1024/1280/1440/1920px深浅色布局；不把Mock冒烟测试当作真实市场验证。
初始实现审查后聚焦后端111项、前端单测6项、浏览器12项通过；Vue构建、后端syntax/flake8和修改文件ESLint通过。全量后端2622通过、39个失败/4个错误；全量前端664通过、38个失败。失败列表与修改前基线完全一致，全量lint既有3个错误也在基线复现，未宣称全量门禁全绿。迁移在临时SQLite执行上下行并对齐模型/唯一约束；开发机PostgreSQL测试连接不可用，未执行生产迁移或生产部署。

提交前自审修复了期限能力回退、缺失Delta到期日选择、Call-only OI导致无依据看跌零分、OI纽约日期边界、多来源OI重复计数、事件参考基线变化遗漏、合约乘数补全、跨日自动解释去重、无IV时真实Straddle计算以及前端到期日刷新；对应行为有离线回归测试。

本版不包含OPRA逐笔方向/大单识别、0DTE高频监控、全市场历史链补采、标的流动性历史校准或交易执行。
没有完整历史时正常展示原始指标和明确初始规则/N/A，通过实际日度采样积累历史，不用未来OI回填过去评分。

PR #383遗留问题修复仅在本地执行离线验证，新增37项回归用例，覆盖密集近月合约预算、现价早期/晚期回退及请求完成时间、Volume日期及覆盖、独立来源期限/30D插值、盘前和夏令时评价。全部期权测试101项、相关行情/API/Celery/任务生命周期测试190项、前端单测6项通过，失败0项；后端syntax/flake8、修改文件严格F检查、组件ESLint及TypeScript/Vue构建通过。本轮未重跑全量门禁或浏览器冒烟，不改变数据库结构、公共API契约、评分阈值或权重，也没有重新访问生产环境或验证外部行情权限。


## PR #386 业务修复与扫描预算

正式扫描要求纽约当前日期本身是 XNYS 交易日、会话日期等于当前日期、距离该日实际收盘至少30分钟。
周末、节假日和下一交易日盘前均拒绝普通正式扫描；提前收盘仍使用交易日历，首个有效日度评分不可覆盖。
Put/Call 来源选择先去重，再优先选择当日完整 Put/Call 且 Call 总量大于零的整套来源；Yahoo 0/0、缺失或昨日成交允许回退 Alpaca，不拼接来源。

单股预演合并同日成功与失败状态，成功清除旧失败，失败删除该股上次有效结果，并在批次 failures 保存简要原因。
全范围扫描重建本轮状态，包括全部失败的情况；摘要和详情仍同一 PostgreSQL transaction 发布，纽约午夜过期。
Preview 数据库发布或合并读取失败仍使任务失败。全失败/部分失败及预算中止通过现有 TaskOutcome 记录 failed/partial，并保留 TaskRecord 结果。
正式列表只使用同日、全局或本人 TaskRecord 中明确记录的逐股结果；原始日度评分不因读取改变。
任务摘要有40条逐股记录/字符上限，因此未记录部分保持未知；页面另显示最近正式任务整轮失败总数及 TaskRecord 来源，不将总数推断成逐股失败。
仅失败而没有快照的近期日期也可选：从最多200条用户可见任务发现日期，已有正式快照日期保持完整；显式历史日期查询不受这个发现窗口限制。

预演/正式/手动扫描继续共用非阻塞 `OPTIONS_INTELLIGENCE` advisory lock，复用 ingestion 与普通 prefork Worker。
Beat 预演在纽约09:30、11:30、13:30、15:30每2小时发布（25分钟消息有效期），正式任务在14:00/17:00检查实际收盘后30分钟（60分钟消息有效期）。
修复前没有扫描总时限。Yahoo 至多查询1个到期日目录+12条期限链，底层单请求默认30秒；应用最多4次尝试、退避合计14秒，
仅按这个请求层估算是13×(4×30+14)=1742秒/股。Alpaca 两个接口各最多50页、单请求20秒，类似估算为100×(4×20+14)=9400秒/股。
100股合计约309.5小时请求等待预算；这是保守故障场景的数量级估算，不能当作严格运行时上界：
yfinance 内部还可能处理 cookie/crumb/重试，httpx 的 timeout 是各网络阶段限制，股票参考报价、DB、计算也需要时间。
因此15:30预演占锁到17:00是明确风险，无法凭串行方式或单请求超时排除。

本次采用最小执行预算：每轮预演最多继续扫描20分钟，并在实际收盘时停止启动下一股（支持提前收盘）。
定时和 API 手动预演均设20分钟 Celery soft limit、21分钟 hard limit；软超时可中断当前股，发布已完成数据及失败状态，未完成计数保留。
Yahoo/Alpaca 期权回退不吞掉软超时；每股完成后原子发布进度，硬时限仅为阻塞调用的最终兜底；强制终止仍保留已发布结果，但正在采集的股票及最终任务摘要可能不完整。
API 自动模式在提交时冻结，避免排队后的预演转成正式采集；整轮交易日固定，跨纽约日期后不再扫描下一股，预演发布也不重新标记旧日期。正式扫描不受预演时限限制，不新增并发请求、队列或历史补扫。
日志包含模式、交易日、耗时、成功、失败、未完成数。即便15:30消息接近25分钟有效期末开始，21分钟兜底仍在17:00之前；提前收盘日最后一轮11:30，13:30/15:30由实际交易时段门禁跳过。
这只解决期权预演长期占锁的问题，不保证共享 Worker 被其他任务占用时的排队时延，也不保证盘后全量快速完成。

验证仅使用已有观察 fixture、本地 SQLite Preview 表与观察 fixture：离线重放100股计算；模拟每股50秒时，15:30开始只完成24股、剩余76股记为未完成；
提前收盘12:50开始、每股60秒时完成10股后停止。另覆盖软超时部分发布、手动任务限时、全失败任务状态与锁释放。
本轮没有连接生产数据库、执行生产性能测试或修改历史评分，也没有运行浏览器/Playwright。
自审还补齐期权详情对 partial 任务的终止轮询处理，避免预算中止后一直显示执行中。

本轮最终检查：相关后端208项、前端13项通过；后端syntax/flake8、期权相关文件严格F检查、TypeScript、相关ESLint及git diff --check通过。未重跑全量门禁，既有Pydantic弃用警告仍存在。

## 个股详情：跨市场玩法适配

统一证券详情对 CN/US/HK 均保留期权 Tab，默认「玩法适配」，原有期权链、指标、图表及显式刷新保留在「期权数据」。
CN/HK 不请求 US 期权接口，显示暂无期权数据；US 未有快照、404 或所选日期无结果同样保留空态和玩法目录。
不扩大采集池，不创建后台任务，不持久化此评分。玩法计算不调用 LLM；原数据页用户主动解释功能保持原边界。

`web/src/utils/optionsStrategies/catalog.ts` 列出53种标准结构及常见扩展，覆盖 OIC 期权策略结构并合并指数Call/Put、
持仓修复等别名；包括单腿、持仓与收益、保护、垂直价差、跨式/宽跨、蝶式/鹰式、日历/对角、比例、合成及套利/融资。
0DTE等到期选择不另算独立玩法。名称旁hint解释各腿、适用情景、盈亏边界和履约/保证金等条件；不据此宣称标的存在可交易合约。
交易前提分组独立于上述结构分类，默认展示「纯买方」4项（买Call/Put、买跨式/宽跨式）；
「含卖出腿」35项包括价差、蝶式、日历、比例、合成等含卖出期权且无正股/预留全额本金前提的结构；
「正股／资金占用」14项优先收纳持股、融券或预留行权/接股本金的结构，含备兑、保护、现金担保、Wheel、转换/反向转换。
每项通过显式`setup`元数据分类，不按策略名称中的买/卖或有限风险标签推断。卡片展示卖出腿、持股/融券/本金前提。
仅买期权不等于低成本；卖出腿组仍可能占用大量保证金，金额取决于合约乘数、报价、数量和账户规则，本页不估算金额。
组内保留结构筛选、搜索、排序与分页（缺分靠后），名次为本组默认分数降序名次；切组清除搜索/结构筛选并回到首页，复用已读日K。
定义参考 [OIC策略库](https://www.optionseducation.org/strategies/all-strategies-en)，
[备兑Put](https://www.optionseducation.org/strategies/all-strategies/covered-put)、
[Call比例价差](https://www.optionseducation.org/strategies/all-strategies/short-ratio-call-spread)及
[Call反向比例价差](https://www.optionseducation.org/strategies/all-strategies/long-ratio-call-spread)用于核对易混淆结构。
评分为本项目启发式，不是OIC评分或回测结论。

默认波段最近10个交易日，短线5个交易日（分别需要11/6根日K），按可用日K观测，不补造缺日。
行情走既有 `daily-bars` 只读接口，向前最多请求120日历天；周期切换复用已载入日K。
显式历史日期在请求与计算两端截断，不读取该日期之后的价格；当日日K保守标为未确认收盘预览。
最近窗口出现非法OHLC、零成交量、同日冲突或数量不足时保留全部玩法但不评分，未知市场日期不猜测。

评分版本 `trend-fit-v1`：

- 方向60：区间收益与对数收盘回归斜率分别按平均真实波幅/末收盘×√观察日数归一化、截断至[-1,1]，以60%/40%合成方向值。
  各策略按偏多、温和偏多、偏空、温和偏空、整理、大幅移动或对应持仓保护目标计算匹配度。
- 延续性25：净位移绝对值÷逐日绝对位移之和；方向型偏好较高延续性，整理/温和/日历型偏好较低延续性。
- 位置15：末收盘在观察区间最高/最低内的位置；方向型按对应端、整理型按中心、大幅移动型按区间外缘评分。
- 仅对可用价格窗口给0–100趋势适配分；套利/融资类依赖同步期权报价、利率、费用及借券条件，始终不硬凑分数。

IV、权利金、成交成本、期限、真实持仓与可交易性不纳入该分数；保护型明确持仓前提，波动型不把已发生移动当成未来波动保证。
默认分数降序、同分按稳定策略ID；缺失两方向排序均靠后。搜索/分类/排序作用于完整目录后再分页（每页8项）。
两视图切换、证券/市场/日期变化及关闭均保留请求代次隔离；日K请求支持取消，失配证券/市场的响应拒绝评分。

验证入口：

```bash
cd web
pnpm exec vitest run src/utils/optionsStrategies/__tests__ src/components/options-intelligence/__tests__ src/components/stocks/__tests__/StockDetailDialog.test.ts
pnpm exec playwright test e2e/option-strategies.spec.ts e2e/options-intelligence.spec.ts
# 可选只读回放：外部JSON含samples[{code,name,market,bars,options}]；不提交生产样本。
FA_OPTIONS_REPLAY_FIXTURE=/path/to/read-only-fixture.json pnpm exec playwright test e2e/option-strategies.spec.ts
```

## Prompt 展示约定

LLM 输入采用 Markdown 任务说明与结论 CSV 多表；表格关联、精度、FA 参考边界及历史缓存兼容见 [LLM Prompt 约定](llm-prompts.md)。
