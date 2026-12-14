# Binance USDⓈ-M Paper Trade（官方 Demo Trading）

## 范围与启动

Paper Trade 是独立的管理员功能。币安 Demo 是余额、持仓、订单、成交和流水的事实源；
FA 不模拟撮合、不生成虚拟本金、不接入 Live，不提供现货、币本位、充值、提现、划转、重置资金或账户模式修改接口。

1. 在币安 App 确认已开通 Demo Trading；进入同一 Demo Trading 账户的 API 管理页面创建 Demo API Key（HMAC 类型），按需授予 Demo 合约交易权限。
2. 在服务端 `.env` 设置：

   ```dotenv
   BINANCE_DEMO_API_KEY=
   BINANCE_DEMO_API_SECRET=
   ```

   将密钥值填入服务端文件，不放入 WebUI、Git 或日志。REST 固定为
   `https://demo-fapi.binance.com`，私有流固定为 `wss://demo-fstream.binance.com/private/ws/<listenKey>`。
   不接受交易 URL override，也不回退生产交易接口。
3. 正常发布（生产项目目录 `~/svr/finance_analysis`，`bash deploy.sh`），或在本地执行
   `uv run alembic upgrade head` 并启动 API、Streamer 与 Trader。现有 Compose 已挂载服务端
   `.env`，无需新增容器、Celery 任务或队列。迁移 `0097_paper_trade` 新建四张独立表；不触碰合约行情、旧 BTC 策略或真实股票持仓。
4. 管理员进入「加密货币 → Paper Trade」，等待 REST 账户、余额、持仓与历史核对。
   对照 App 的权益、钱包余额、可用余额及持仓，确认同一账户。连接校验不会提交订单。
   账户 alias 在首次读取时在任何成交写入前绑定；同一账户换 Key 可以继续核对，不支持切换到另一账户并混合历史。

密钥配置后账户同步自动运行。管理员在页面使用独立「Demo 交易总开关」，数据库默认 false（迁移 0099）。
管理员选择代码预设后，只有总开关开启才新增自动仓位。开启总开关前必须已连接账户、快照新鲜完整、未处于风控清仓状态且账户空仓（无非零持仓、无未成交挂单/条件单及待核对委托）。关闭总开关阻止新开仓委托，不取消现有交易所订单、也不平仓；组合减仓、保护单核对与风险管理继续。重新启用不补做旧 K 信号。
Paper 与 Live 共同跟随所选策略发布的目标仓位和止损。账户权益用于委托定量；账户回撤本身不会触发清仓或关闭开关。升级前已进入清仓状态的账户继续核对并完成原清仓，再由管理员手动开启。
停止账户连接需要移除密钥并重启 Trader；不自动撤销币安端订单。
公开合约行情独立运行，Demo 配置缺失、认证失败、网络中断时不影响公共行情。

## 持仓与订单管理

FA 管理员不在本站执行手动开仓、平仓或撤单操作（除统一杠杆调整外，所有手动开平仓/撤单接口与 UI 入口已在迁移 `0113_contract_risk_state` 随旧框架一并删除）；如需临时人工处理账户，直接在币安端操作。
自动执行仅支持单向持仓（One-way mode），双向持仓仍可读；自动策略的“双向”表示可持有单一净多或净空，不是同时持有双边仓位。管理员可在 Demo 页对当前策略池一次确认调整 1–10 倍杠杆。保证金模式由交易所管理。

HTTP 202 表示杠杆调整命令已持久化、等待 Trader 执行；交易所 ACK 不代表成交。网络超时/不确定结果
保存 UNKNOWN，并按固定 client order ID 核对，绝不盲目重复写订单。存在未解决订单时阻止该合约新增交易。
条件单 FINISHED 只代表触发后的订单生命周期结束，实际成交另以成交记录确认。
浏览器只轮询 FA 管理员 API，不连接币安私有接口。

## 自动策略

每套预设在模拟、Demo、Live 共用同一目标组合。Trader 取策略声明池、共享行情目录与两个交易所可交易 USDT 永续目录的交集，
按策略窗口选仓，模型在止损、调仓或加仓时将有符号的目标权益占比与模拟状态原子保存到 PostgreSQL。
模拟发布 1× 基础权重及灵活目标倍数，研究同时公布固定 1× 与灵活结果。Demo 和 Live 将策略权重的绝对值作为目标保证金占权益比例。
目标名义金额 = 本账户权益 × 权重绝对值 × 本合约已同步杠杆。数量按报价和交易所步长取整，按实际持仓与目标数量的差额下单。
例如权益 1,000 USDT、策略权重 +20%、杠杆 5× 时，目标是名义价值 1,000 USDT 的多仓。
管理员用 `PUT /api/v1/crypto/paper-trade/leverage/mode` 切换账户模式，风控清仓或委托待核对时须等待。
固定模式在策略池内统一调整 1–10 倍。灵活模式按策略目标、标记价和开仓成本的保护距离、名义档位及可用保证金确定 1–20 倍整数。
Trader 可直接调整持仓杠杆。加仓和部分减仓等持久化杠杆命令获账户快照确认后执行。调低倍数所需保证金不足时先执行只减仓委托，待成交后重新核对。全平及反手的平仓腿立即按实仓数量执行。
双引擎与 M02 在各自决策窗口重估，名义偏差低于 15% 时可只调杠杆。海龟在入场及加单元时定档，TradFi 在入场时定档。四者毛敞口上限依次为 3×、6×、2×、3×，保证金上限 100%。
各合约按自己的倍数计算。倍数缺失或超出范围时，暂停需要该倍数的调仓，清仓及反手的平仓步骤按实际持仓执行。
开仓、加仓前核对组合已用初始保证金与新增保证金之和不超过权益，新增保证金也必须在账户可用余额以内。

Paper 和 Live 页面均可查看目标合约及权益占比、执行命令状态、拒绝原因。选中策略后，以新的有效决策开始新增仓位。
单向净仓按目标差额调仓，反手先进行 reduce-only 平仓，再核对真实成交。标的股票或商品休市时，币安状态为 `TRADING` 的永续合约仍可提交。
合约规格、最小名义金额、可用保证金、报价偏离及外部持仓/挂单冲突可能导致实际成交有别于目标。
模型在每轮更新止损；Trader 根据模型退出，同时为已核对的仓位在交易所建立独立 reduce-only 保护单。
写请求先持久化声明，再由 leader 发送。结果不确定时按原始客户订单 ID 查询。
迁移 `0113_contract_risk_state` 已彻底删除旧单合约 `paper_strategy` / `paper_intent` 执行框架与历史持仓保护逻辑；若迁移前旧表有记录，自动关闭 Paper 总开关并置 `liquidating=True`，由 Trader 立即撤销全部挂单/条件单并市价清仓旧持仓。
统一调整使用管理员接口 `POST /api/v1/crypto/paper-trade/leverage/batch`，提交 `leverage`、确认时的完整 `symbols` 和 UUID `request_id`。服务器核对当前共同可交易策略池，原子保存批次及逐合约命令；相同请求可安全重放。
仅修改本次确认的合约。已符合倍数的合约经账户快照确认，超时请求等待核对，界面分别显示已确认、待核对及失败原因。单合约杠杆接口 `POST /api/v1/crypto/paper-trade/leverage` 保持可用。
管理员提交杠杆调整后可在执行记录查看核对结果，交易所返回的当前倍数在下一次账户同步后更新。

## 数据与状态

- `contract_execution`：按环境隔离组合订单、保护单、清仓单和管理员杠杆操作，记录请求、交易所归属、状态及原因。
- `contract_risk_state`：保留历史回撤记录，并跟踪既有清仓任务的完成状态（迁移 0113）。
- `paper_exchange_record`：普通/Algo 订单、成交、收入流水，按交易所原生 ID 去重；金额保留原始 Decimal 字符串。
- `paper_account_snapshot`：约每分钟保存权益快照，最近点持续更新；账户快照接口返回最近 1,440 个点。
- Redis 只存短期连接状态，独立 Trader leader 负责账户 I/O；每次执行前确认 leader。
- 普通订单及成交推送按真实 ID 去重保存，账户/Algo 变化触发 REST 核对；连接、重连及周期性轮询都核对账户、订单、成交、流水。
  首次同步近期 7 天（共享池、持仓、挂单、策略及收入流水涉及标的），之后重叠窗口增量同步，
  超过交易所保留/分页限制时停止自动执行。App 非共享标的的已成交交易通过账户流水发现，
  挂单通过账户级 openOrders 发现；首次连接前已经取消且未成交的非共享标的订单可能无法发现。
- 账户累计净收益统计已同步 USDT 已实现盈亏、手续费和资金费，不计转账。
  订单、条件单、持仓与成交均由 `contract_execution` 归属标注为 `STRATEGY`（FA 策略）或 `EXTERNAL`（App / 外部）。

## 验证与官方契约

默认离线测试使用 MockTransport、隔离测试存储与浏览器路由拦截，不使用真实密钥或发送外部交易请求。
实际 Demo 账户的权限及具体标的/接口支持需配置后由管理员手动核对。
若 Demo 不支持某能力，保留已取得的账户只读信息，执行状态显示暂不可用。

参考（实施时 2026-11-25）：

- [Binance Demo Trading 账户与 API 创建](https://www.binance.com/en-KZ/support/faq/detail/9be58f73e5e14338809e3b705b9687dd)
- [USD-M General Info（Demo endpoint、签名、未知结果）](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/general-info)
- [USD-M REST Trade（普通/Algo 订单）](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/trade)
- [User Data Streams（连接、账户、成交与 ALGO_UPDATE）](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/user-data-streams)
- [USD-M Change Log](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/change-log)
- [Account REST API](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/account)
- [Market Data REST（交易规格、TradFi Trading Schedule）](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/market-data)

## Strategy（0102 起）

管理员在 `/crypto/strategy` 查看三套预设的静态历史回测。

迁移 `0106_retire_contract_presets` 清理了历史 EMA Cross / Perpetual Drive 预设；迁移 `0113_contract_risk_state` 进一步彻底删除旧单合约 `paper_strategy` / `paper_intent` 表与手动平仓/撤单入口，并对旧框架存量持仓触发自动清仓。

切换使用最近完整账户快照，同一事务冻结上一期结束权益和下一期开始权益。账户目录 API 中的实盘切换收益是已结束区间的账户权益差（USDT）之和，包含外部交易及资金转入转出；经完整样本外回测核验的策略展示 1,000 USDT 基准回测净收益及年化/回撤摘要，其余验证策略回测收益保持为空。


## 开平仓通知

本页「开平仓通知」默认关闭，独立于交易开关。开启后，新成交按交易所成交 ID 逐笔通知，包含成交方向、时间、价格、数量、费用、当笔盈亏及完整对账快照中的持仓与权益。累计总收益为已同步 USDT 已实现损益、手续费、资金费与当前浮盈亏之和。首次开启和重新开启均从开启时刻开始。

通知写入开启开关的管理员的个人消息中心，外部推送到 Telegram 群组的策略成交话题（21）。同一标的在账户取样期间有成交时，等待下一次稳定对账后发送。

## 账户权益曲线

Paper 和 Live 默认显示最近 24 小时，可选最近 1、6、24 小时，7、30、90 天，1 年（365 天）、全部或自定义起止分钟。
短区间（不超过 24 小时的快捷选项）复用账户轮询。长区间和自定义范围分别通过管理员只读接口
`GET /api/v1/crypto/paper-trade/equity` 或 `GET /api/v1/crypto/live-trade/equity` 查询本地历史。
参数 `start`、`end` 为带时区的时间点，左闭右开，省略两者取全部。界面按所选时区输入，包含结束分钟，提交 UTC。
返回 `total` 与 `points`（时间和权益）。超过 2,880 条时按时间顺序分 720 组，每组保留首尾有效点、高低点及首个缺失点，原始记录不变。
图中区间权益变化为首末有效 `totalMarginBalance` 之差，包含未实现盈亏及资金划转。

曲线上的紫色「换」标记表示交易策略切换。悬停查看切换详情，点击标记或使用图下的左右按钮逐条查看。
账户快照的 `strategy_switches` 根据本环境保留的相邻策略周期生成，仅记录策略不同的切换，排除首次选择和同策略重新分段。
时间和权益取上一周期的 `ended_at` 与 `end_equity`，避免重新启用交易后下一周期基线变化。标记按所选范围独立展示，不参与曲线采样和区间权益计算。

## 策略执行记录

「合约杠杆」上方按执行期展示账户表现。管理员只读接口 `GET /api/v1/crypto/paper-trade/strategy-periods` 仅查询本地 Demo 数据。
此处展示整段账户权益变化。[策略绩效分析](strategy-performance.md)单独统计可归属到系统策略的已平仓收益，两者的收益、笔数和回撤口径不同。
每个保留的 `crypto_strategy_period` 独立一行，同策略再次执行也分开。当前期置顶，其余按开始时间倒序，可点击表头排序。
关闭自动交易仅禁止新增仓位，当前期仍保留。每分钟刷新，切换策略、操作总开关和手动刷新也会更新。

- 历史按冻结的起止权益结算，当前截至本期最近账户同步。收益为账户权益差（USDT），含浮盈亏、外部交易及资金进出。收益率除以期初权益，按实际经过时间复利折算至 365 天。短期年化波动大，无法计算时留空。
- 最大回撤为从此前最高权益下跌的最大比例（正数）。使用期初、期内全部已存权益快照及结算权益，独立于图表采样和时间范围。缺失快照或两次采样之间的波动可能使回撤被低估。
- 成交按执行期内本账户已同步的交易所成交逐笔统计，部分成交分别计数。按实际时长折算每 24 小时笔数。历史区间含起点、不含终点，当前期包含截至同步时的成交。
- 执行时长包含空仓时间。持仓时间从期初空仓按买卖方向和数量还原，至少一个合约有持仓即计时，多空和多合约重叠只计一次。无法核对期末仓位时显示「—」。成交缺失可能影响笔数和持仓时间。
