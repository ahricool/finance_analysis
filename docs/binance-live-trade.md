# Binance Live Trade（USDⓈ-M USDT 永续）

## 账户与执行

每套预设在模拟、Demo、Live 共用同一目标组合。Trader 取策略声明池、共享行情目录与两个交易所可交易 USDT 永续目录的交集，
按策略窗口选仓，模型在止损、调仓或加仓时将有符号的目标权益占比与模拟状态原子保存到 PostgreSQL。
模拟发布 1× 基础权重及灵活目标倍数，研究同时公布固定 1× 与灵活结果。Demo 和 Live 将策略权重的绝对值作为目标保证金占权益比例。
目标名义金额 = 开仓时扣除外部仓位保证金与挂单占用后的权益 × 权重绝对值 × 本合约已同步杠杆。数量按报价和交易所步长取整，只调整策略份额。
例如权益 1,000 USDT、策略权重 +20%、杠杆 5× 时，目标是名义价值 1,000 USDT 的多仓。
管理员用 `PUT /api/v1/crypto/live-trade/leverage/mode` 切换账户模式，风控清仓或委托待核对时须等待。
固定模式在策略池内统一调整 1–10 倍。灵活模式按策略目标、标记价和开仓成本的保护距离、名义档位及可用保证金确定 1–20 倍整数。
Trader 可直接调整持仓杠杆。加仓和部分减仓等持久化杠杆命令获账户快照确认后执行。调低倍数所需保证金不足时先执行只减仓委托，待成交后重新核对。全平及反手的平仓腿立即按策略实际数量执行。
双引擎与 M02 在各自决策窗口重估，名义偏差低于 15% 时可只调杠杆。海龟在入场及加单元时定档，TradFi 在入场时定档。四者毛敞口上限依次为 3×、6×、2×、3×，保证金上限 100%。
各合约按自己的倍数计算。倍数缺失或超出范围时，暂停需要该倍数的调仓，清仓及反手的平仓步骤按策略份额执行。
开仓、加仓前核对组合已用初始保证金与新增保证金之和不超过权益，新增保证金也必须在账户可用余额以内。

Live 使用独立密钥，REST 固定 `https://fapi.binance.com`。普通读取、私有流监听与显式交易方法分别限定用途。
自动交易总开关打开后，Trader 才为选中的策略提交实际市价调仓及保护单。开启总开关前必须已连接账户、快照新鲜完整、未处于风控清仓状态且账户空仓（无非零持仓、无未成交挂单/条件单及待核对委托）。开关关闭后继续核对历史与待定命令。
Paper 与 Live 共同跟随所选策略发布的目标仓位和止损。账户权益用于委托定量；账户回撤本身不会触发清仓或关闭开关。升级前已进入清仓状态的账户继续核对并完成原清仓，再由管理员手动开启。
永续合约按币安的合约状态校验。标的市场休市时，状态为 `TRADING` 的合约仍可提交，订单结果以交易所回执和成交记录为准。
独立手动杠杆操作由管理员在 Live 页确认，关闭自动交易时也可使用；管理员不在 FA 上进行任何手动开仓、平仓或撤单操作。迁移 0108 将旧版只读开关复位为关闭。
统一调整使用管理员接口 `POST /api/v1/crypto/live-trade/leverage/batch`，提交 `leverage`、确认时的完整 `symbols` 和 UUID `request_id`。服务器核对当前共同可交易策略池，原子保存批次及逐合约命令；相同请求可安全重放。
仅修改本次确认的合约。已符合倍数的合约经账户快照确认，超时请求等待核对，界面分别显示已确认、待核对及失败原因。单合约杠杆接口 `POST /api/v1/crypto/live-trade/leverage` 保持可用。
组合与执行状态见「实盘交易」的目标仓位和执行记录。

## 配置和部署

在币安正式账户 API 管理中创建 HMAC 密钥，账户监控需要读取权限，执行下单和手动调整杠杆需要对应的 USD-M 合约交易权限。
服务端 `.env` 配置：

```dotenv
BINANCE_LIVE_API_KEY=
BINANCE_LIVE_API_SECRET=
```

不要复制 Demo 凭据或把密钥提供给浏览器/Git。正式环境现有 Compose 已挂载 `.env`。
代码合入并生成 SHA 镜像后，按现有流程在 `~/svr/finance_analysis` 执行 `bash deploy.sh`。
迁移 `0098_live_trade` 位于 Demo 0097 之后，新增四张独立表；另有 0099 单独保存按用户要求迁移的 Demo 总开关。0108 增加按环境隔离的组合指令和模型目标。
首次配置密钥或修改密钥需要重启应用与 Trader（正常发布即可）。

管理员进入「加密货币 → Live Trade」，核对权益、余额和持仓与 Binance App 一致。
未配密钥不启动私有 reader，页面仍可读取本地开关；认证/同步失败显示实际状态。
首次读到账户 alias 时绑定该正式账户，使用其他账户的密钥时拒绝混合历史，保留旧数据并显示同步失败。

## 账户数据和开关

- Trader leader 独立启动账户协程，连接后以 REST 核对账户、余额、持仓、杠杆/保证金、普通/Algo 订单及收入流水。
  ORDER_TRADE_UPDATE 按真实交易所 ID 持久化订单/成交；账户和 Algo 更新触发 REST 核对。
  断线重连与周期性 REST 同步独立于浏览器和开关。
- 只显示 USDT 本位永续合约的持仓、订单及成交；账户总额是交易所 USD-M 返回值，多资产模式可能以 USD 计价。
  初次同步近期 7 天；增量重叠窗口补足，保存后持续积累。历史交易所保留期限、分页和可发现标的限制仍适用：
  已成交的外部标的由账户收入流水发现，当前挂单由账户级查询发现；
  首次连接之前已取消且无成交、且不在共享行情池的历史订单可能无法发现。
- 实际成交、手续费及资金费采用币安原始 Decimal 字符串，所有时间为 UTC；账户交易净收益汇总已同步 USDT
  REALIZED_PNL、COMMISSION、FUNDING_FEE，不计资金划转。首次没有有效同步数据时显示缺失。
- PostgreSQL `live_trade_control` 唯一账户开关，缺记录默认 false。管理员 PUT 写本地控制并在
  `live_trade_control_event` 同事务记录操作者 ID、变更时间、前后状态。GET 不写业务状态。
  `live_exchange_record` 与 `live_account_snapshot` 持久化实际历史和权益；Redis 只储存短期连接状态。
- 自动委托先保存环境、策略区间、决策版本、合约和稳定的订单 ID。超时或响应缺失后只按原 ID 核对。
- 客户端只提交组合所需的市价单、仅减仓保护单及其撤销、管理员确认的合约杠杆设置。浏览器只调用 FA 管理员 API。

## 官方文档

- [USD-M General Info](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/general-info)
- [USD-M User Data Streams](https://developers.binance.com/en/docs/products/derivatives-trading-usds-futures/user-data-streams)
- [USD-M account REST](https://developers.binance.com/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/rest-api/account)
- [Binance Key 管理](https://www.binance.com/en/support/faq/detail/360002502072)

离线测试使用隔离数据库和 MockTransport 核查账户隔离、比例配仓、总开关、超时核对与手动杠杆设置。


## 开平仓通知

本页「开平仓通知」默认关闭，独立于交易开关。开启后，新成交按交易所成交 ID 逐笔通知，包含成交方向、时间、价格、数量、费用、当笔盈亏及完整对账快照中的持仓与权益。累计总收益为已同步 USDT 已实现损益、手续费、资金费与当前浮盈亏之和。首次开启和重新开启均从开启时刻开始。

通知写入开启开关的管理员的个人消息中心，外部推送到 Telegram 群组的策略成交话题（21）。同一标的在账户取样期间有成交时，等待下一次稳定对账后发送。

实盘账户权益曲线默认显示最近 24 小时，长区间和自定义时间通过管理员只读接口
`GET /api/v1/crypto/live-trade/equity` 查询实盘快照。[时间范围及采样规则](binance-paper-trade.md#账户权益曲线)与模拟盘一致。
紫色「换」标记使用实盘账户的策略切换记录。点击可查看前后策略、切换时间和结算权益，左右按钮可以逐条浏览。

## 策略执行记录

管理员只读接口 `GET /api/v1/crypto/live-trade/strategy-periods` 仅查询本地实盘数据。
「合约杠杆」上方展示当前与历史执行期的实盘账户表现，[计算规则](binance-paper-trade.md#策略执行记录)与模拟盘一致。仅统计策略收益。外部交易和转账保留在账户视图。[手动干预与仓位归属](binance-paper-trade.md#手动干预与仓位归属)与 Paper 共用规则。
