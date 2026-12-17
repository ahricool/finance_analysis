# Kronos 日 K 预测

普通 Celery Worker 使用与 Codex 相同的 SSH 连接配置，在 Apple Silicon 宿主机按任务启动 Python 3.12 和 PyTorch MPS。股票及合约的分钟行情和短线提醒独立运行。Streamer 不再调度预测。

迁移 `0120_retire_minute_forecast` 删除股票和合约共用的分钟预测开关表，降级只重建空表。原分钟预测、收盘试算及开关 API 已移除，Redis 中旧预测按已有 TTL 自然过期。日 K 快照、误差和短线提醒表保持不变。

## CN / US 日 K

- 日线同步完成写库和缺数重试后，为对应市场入队 `analysis.kronos_daily_forecast`。工作日增量、月度全量和手动日线同步均走同一路径，部分同步成功时使用已存当日闭合线。任务复用 `cn_daily_sync` / `us_daily_sync` 完整证券范围和原有前复权数据。
- 使用截至本次同步交易日的最近 15–240 根前复权日线，预测未来最多 10 个交易日。市场交易日历决定日期，日历边界只使用已知交易日。两个市场共用一个 PostgreSQL 任务锁，避免并行加载两份模型。每个任务开一个 SSH 会话，相同窗口长度的标的每批最多 10 个。
- PostgreSQL `daily_forecast_snapshot` 按市场事务替换，一只标的只有一行最新快照。只有全部批次完成且远端命令成功退出后才发布。连接、协议、模型、权重或退出状态异常时保留上一批。缺少同步日收盘线、历史不足或单只预测无效的证券在新批次中省略；当批次传输成功时，任务结果记录预测覆盖率。迁移为 `0094_daily_kronos_forecast`。
- 最新批次替换前，使用已确认的下一交易日收盘价核对上一批的第一步。预测须在目标日开市前生成，按 DB 中最新前复权基准收盘价调整比较口径。同一标的同一目标日只累计一次，模型和权重切换后重新统计。PostgreSQL `daily_forecast_accuracy` 保存每只标的最近一次误差、累计样本数及误差总和，迁移为 `0095_daily_forecast_accuracy`。
- 已鉴权的 `GET /api/v1/market-data/daily-bars/{symbol}` 在 `forecast` 字段附带最新预测及误差统计，日线范围须包含基准交易日。预测蜡烛按交易日连续排列，横轴显示实际目标日期。Kronos 面板保留显示开关和预测开高低收、误差详情。空心蜡烛独立于真实行情与技术指标。

## Apple Silicon 部署

首次从常驻服务升级时先同步生产目录，以便加载新版发布脚本。以后使用常规入口 `bash deploy.sh`。

```sh
cd ~/svr/finance_analysis
git pull --ff-only origin main
bash deploy.sh
```

1. 在宿主机安装 `uv` 并开启 SSH 远程登录。普通 Worker 从挂载的 `.env` 读取 `LLM_CLI_SSH_HOST`、`LLM_CLI_SSH_PORT`、`LLM_CLI_SSH_USERNAME` 和 `LLM_CLI_SSH_PASSWORD`。默认地址为 `host.docker.internal`，使用能执行部署目录下命令的 macOS 账号。无需启用任何 LLM 推理后端。
2. 发布脚本在 `.git/finance-deploy/kronos/` 准备固定的源码、权重、tokenizer、独立 Python 环境和带版本的可执行脚本。它仅向普通 Worker 注入命令路径和宿主机 Ed25519 公钥以验证 SSH 身份。模型默认 `KRONOS_MODEL=small`，可选 `base`。使用 `large` 需在部署环境设置 `KRONOS_LARGE_CHECKPOINT`，目录应有 `config.json` 和 `model.safetensors`。
3. 暂停 Beat 前，目标 Worker 镜像通过 SSH 运行一次合成日线推理，核对模型、版本和 MPS，失败时先检查 SSH 连接、主机密钥和文件权限。旧 Worker、Streamer 和 API 退出后，发布脚本卸载旧版 `cool.ahri.finance-analysis.kronos` 并删除其登录启动项。无需常驻服务或 HTTP 端口。
4. 查看发布记录用 `bash deploy.sh --status`。从已部署 Worker 手动验证可用 `bash deploy.sh exec -T worker python -m finance_analysis.daily_forecast.ssh`，仅执行合成输入，不读写业务数据。

## 独立运行

开发默认关闭。手动准备时在目标 Mac 执行 `python3 scripts/kronos_host.py --state "$HOME/.local/share/fa-kronos" --model small`。将生成的 `manifest.json` 中的 `cli` 绝对路径设为 `KRONOS_CLI_PATH`，将目标 SSH 主机 `/etc/ssh/ssh_host_ed25519_key.pub` 的第二列设为 `KRONOS_SSH_HOST_KEY`。确认 `KRONOS_MODEL` 和 SSH 连接配置匹配。设置显式路径会跳过本地准备。生产要关闭自动准备和日 K 任务时，清空路径并以 `DEPLOY_KRONOS_HOST=off bash deploy.sh` 发布。

SSH 仅执行固定路径，按行收发 JSON。命令先返回模型身份，再逐批读取日 K 数据。标准输入关闭即退出，空闲时限 180 秒，启动及每批推理时限各 120 秒。命令失败时检查 Worker 任务错误，修复后可重跑对应市场日线同步。
