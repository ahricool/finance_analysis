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
管理员选择代码预设后，只有总开关开启才新增自动仓位。开启总开关前必须已连接账户、快照新鲜完整、未处于风控清仓状态且账户空仓（无非零持仓、无未成交挂单/条件单及待核对委托）；手动开启时会以当前权益重置最高权益水位线（`contract_risk_state`，迁移 0113）。关闭总开关阻止新开仓委托，不取消现有交易所订单、也不平仓；组合减仓、保护单核对与风险管理继续。重新启用不补做旧 K 信号。
当开关处于开启状态且账户权益相对最高水位回撤超过 15% 时，系统自动关闭交易开关、撤销挂单与保护单、市价清仓全部持仓，并写入站内通知与推送 Telegram 策略成交话题；清仓完成前禁止重新开启，手动再次开启后重新计算最高点。
停止账户连接需要移除密钥并重启 Trader；不自动撤销币安端订单。
公开合约行情独立运行，Demo 配置缺失、认证失败、网络中断时不影响公共行情。

## 持仓与订单管理

FA 管理员不在本站执行手动开仓、平仓或撤单操作（除统一杠杆调整外，所有手动开平仓/撤单接口与 UI 入口已在迁移 `0113_contract_risk_state` 随旧框架一并删除）；如需临时人工处理账户，直接在币安端操作。
自动执行仅支持单向持仓（One-way mode），双向持仓仍可读且在回撤熔断清仓时支持双边平仓；自动策略的“双向”表示可持有单一净多或净空，不是同时持有双边仓位。管理员可在 Demo 页对当前策略池一次确认调整 1–10 倍杠杆。保证金模式由交易所管理。

HTTP 202 表示杠杆调整命令已持久化、等待 Trader 执行；交易所 ACK 不代表成交。网络超时/不确定结果
保存 UNKNOWN，并按固定 client order ID 核对，绝不盲目重复写订单。存在未解决订单时阻止该合约新增交易。
条件单 FINISHED 只代表触发后的订单生命周期结束，实际成交另以成交记录确认。
浏览器只轮询 FA 管理员 API，不连接币安私有接口。

## 自动策略

五套预设在模拟、Demo、Live 共用同一目标组合。Trader 取共享池与两个交易所可交易 USDT 永续目录的交集，
按策略窗口选仓，模型在止损、调仓或加仓时将有符号的目标权益占比与模拟状态原子保存到 PostgreSQL。
各环境按本账户权益计算名义金额，按交易所报价和数量步长取整。策略目标总敞口上限为 100%，
每个环境独立选择策略、绑定账户、核对实际持仓及成交。杠杆由管理员在各自账户页用横向滑块统一设定（整数 1–10 倍），
只影响交易所保证金。模型的仓位百分比独立于这个设置。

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
- `contract_risk_state`：按环境持久化最高权益水位线、15% 回撤熔断状态与强平清仓标记（迁移 0113）。
- `paper_exchange_record`：普通/Algo 订单、成交、收入流水，按交易所原生 ID 去重；金额保留原始 Decimal 字符串。
- `paper_account_snapshot`：约每分钟保存权益快照，最近点持续更新；页面显示最近 1440 个点。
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

管理员在 `/crypto/strategy` 查看五套预设的静态历史回测。历史策略键保持可读，进取预设已使用无杠杆总敞口上限。

迁移 `0106_retire_contract_presets` 清理了历史 EMA Cross / Perpetual Drive 预设；迁移 `0113_contract_risk_state` 进一步彻底删除旧单合约 `paper_strategy` / `paper_intent` 表与手动平仓/撤单入口，并对旧框架存量持仓触发自动清仓。

切换使用最近完整账户快照，同一事务冻结上一期结束权益和下一期开始权益。账户目录 API 中的实盘切换收益是已结束区间的账户权益差（USDT）之和，包含外部交易及资金转入转出；经完整样本外回测核验的策略展示 1,000 USDT 基准回测净收益及年化/回撤摘要，其余验证策略回测收益保持为空。


## 开平仓通知

本页「开平仓通知」默认关闭，独立于交易开关。开启后，新成交按交易所成交 ID 逐笔通知，包含成交方向、时间、价格、数量、费用、当笔盈亏及完整对账快照中的持仓与权益。累计总收益为已同步 USDT 已实现损益、手续费、资金费与当前浮盈亏之和。首次开启和重新开启均从开启时刻开始。

通知写入开启开关的管理员的个人消息中心，外部推送到 Telegram 群组的策略成交话题（21）。同一标的在账户取样期间有成交时，等待下一次稳定对账后发送。
