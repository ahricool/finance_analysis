# 消息中心与通知

`notification` 是系统消息的唯一持久化事实源。业务产生消息后，`NotificationService.send()` 先写入 PostgreSQL，再调用原有 Noise Control，并向 Telegram best-effort 推送。没有渠道、路由未命中、降噪抑制或外部推送失败，都不会删除已保存的消息。入库失败记录异常，不阻断核心分析或任务。

## 入库与外部推送结果

`send()` 返回 `NotificationResult`：`notification_id` 非空表示消息已入库；`push_attempted` 表示实际尝试了外推；`push_sent` 表示至少一个渠道成功。`channel_results` 记录各实际尝试渠道的布尔结果；上述推送字段不写入 `notification` 表。美股盘后复盘及其专属通知已由 `0089_retire_us_postmarket` 退役。

业务状态仅依据 `notification_id is not None` 推进。`push=False`、无渠道和 Noise Control suppress 均返回未尝试推送，不产生任务异常；外推失败记录日志和渠道结果，不自动重跑业务或重新生成通知。入库失败仍可尝试推送，但不能标记业务消息已处理。

`content` 始终保存完整正文；可选 `push_content` 供渠道推送及原有 Noise Control 内容哈希使用，未传则使用 `content`。显式 dedup/cooldown key 语义不变。A股收盘前保存完整报告，外推简版摘要。


## 数据与用户范围

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| id | INTEGER | 主键 |
| uid | INTEGER NULL，外键 users.id | 非空为用户消息；空为全局消息 |
| title | VARCHAR(300) | 标题，默认从内容首个非空行提取 |
| content | TEXT | 完整 Markdown |
| message_type | VARCHAR(11) | 站内业务类型，必填，数据库校验枚举 |
| route_type | VARCHAR(32) | report / alert / system_error |
| severity | VARCHAR(16) | 复用现有严重级别及默认推断 |
| created_at | TIMESTAMPTZ | aware UTC 创建时间 |

索引：created_at、(uid, created_at)、(route_type, created_at)、(severity, created_at)。不保存任何渠道、投递状态、失败原因或重试信息，不创建 Delivery 表。

API 从认证会话取得 uid；列表和详情均只允许 `uid = 当前用户 OR uid IS NULL`。管理员也遵循此范围。客户端不能指定其他用户范围；无权限详情返回 404。

## API 与页面

- `GET /api/v1/notifications`：page（默认 1）、page_size（默认 20，最大 100）、keyword（标题及正文）、route_type、message_type（可重复，多值取并集）、severity、start_time、end_time。时间接受 ISO 8601；默认按 created_at DESC、id DESC 排序。返回 items / total / page / page_size，列表只返回最多 240 字符的 content_preview。
- `GET /api/v1/notifications/{id}`：完整 Markdown 正文，无投递状态。
- 头像菜单“消息中心”进入 `/notifications`，不加入顶部导航。筛选时间输入按右上角菜单所选时区转换为 UTC，消息时间沿用应用展示时区；详情复用现有安全 Markdown renderer。

不包含已读、红点、删除、收藏、统计功能。

时间线按最新消息优先排列，超过 240 字的消息可原位展开。WS `/api/v1/notifications/ws` 和回落 SSE `/api/v1/notifications/events` 使用与列表相同的权限、分页和筛选条件，连接时立即推送，随后每 15 秒推送当前页快照。

迁移 `0114_notification_types` 为旧消息回填研究报告、财经日历、短线机会、策略成交、风险控制、市场提醒或系统异常。旧提醒缺少可识别的业务标识时归入市场提醒。所有新消息必须显式指定站内业务类型，Telegram 继续使用原有 route_type、topic 和降噪配置。

## 业务边界

[盘中确认提醒](intraday-confirmation.md#盘中通知)由管理员按市场启用，A 股、美股均默认关闭。开关同时控制站内消息和 Telegram 推送。

双市场持仓复盘、信号中心、期权日报、盘中确认、日内模拟开平仓和任务错误统一使用 NotificationService。已知用户归属向下传 uid；无法确定时保持 NULL。一次业务消息只调用一次 send，渠道循环不写库。个股决策仪表盘及其单股/汇总推送已删除。

报告不再自动写本地文件或 timeline_entries。Timeline 只保留宏观与财报事件；旧 timeline_entries 表暂时保留，无报告读写入口。研究结果和任务执行统计仍属于各自业务领域，不作为消息中心的数据来源。

Calendar 仍保存 earnings / macro 真实事件。日历现有“日期、准确时间、session 实质变化”规则生成提醒后只调用 NotificationService，不再在 FinanceEvent 上记录通知标记或 fingerprint；推送去重键只传给原有 Noise Control。

## 升级

Alembic `0049_notification_center` 接在 `0048_trend_duration_days` 后：创建消息表及索引，执行 `DELETE FROM timeline_entries`，删除 finance_events 的 notified_at / notification_fingerprint 两列。保留全部现存财经事件，不搬运任何旧报告或旧推送状态。清理不可逆，downgrade 明确拒绝。

上线需一起更新应用和 Worker，避免旧进程继续写 Timeline 或访问已删除列。生产库升级会清空旧 Timeline 报告；迁移测试在独立测试库验证。

通用 `notification/noise_control.py` 保持原实现；dedup、cooldown、quiet hours、severity 和 in-flight reservation 没有迁移到 Redis/PostgreSQL，也没有重设计。


### Telegram 话题

群组 `-1005667306135` 由部署设置 `TELEGRAM_CHAT_ID` 和 `TELEGRAM_BOT_TOKEN`。业务发送时指定话题，文本分段、纯文本降级和图片沿用原话题。

| 话题 | ID | 来源 |
| --- | --- | --- |
| 运维 | 10 | 任务异常 |
| 市场研究 | 15 | 信号中心、期权日报、财经日历改期、盘中确认、所有用户持仓复盘 |
| 短线机会 | 18 | 股票、ETF 与合约分钟形态 |
| 策略成交 | 21 | 日内模拟、股票策略模拟、合约策略模拟、Paper 和 Live 成交 |
| 其他 | 24 | 尚未归类的来源 |

持仓复盘与 Paper / Live 成交包含账户信息，群成员可阅读。站内仍按 uid 隔离。迁移 0111 删除用户资料中的历史通知地址与凭据。消息表保存业务正文，历史记录继续可读。
