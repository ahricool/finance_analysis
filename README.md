# Finance Analysis

多市场证券研究、行情、模拟组合与交易系统。股票和 ETF 持仓、站内策略模拟、Binance Demo、Binance Live 各自记账。研究结果和模拟净值不会自动写入交易账户。

## 从哪里开始读

| 业务 | 代码入口 | 说明 |
| --- | --- | --- |
| Web 与 API | [Vue](web/src/main.ts) · [FastAPI 路由](src/finance_analysis/interfaces/api/v1/router.py) | [前端约定](web/AGENTS.md) |
| 证券和行情 | [行情服务](src/finance_analysis/integrations/market_data/service.py) · [Streamer](src/finance_analysis/market_stream/service.py) | [行情源](docs/market-data-providers.md) · [实时缓存](docs/market-streamer.md) |
| 研究与筛选 | [趋势](src/finance_analysis/trend_following) · [轮动](src/finance_analysis/etf_rotation) · [共振](src/finance_analysis/confluence) · [信号中心](src/finance_analysis/signal_center) | [趋势买点](docs/trend-entry.md) · [共振口径](docs/confluence.md) · [信号中心](docs/signal-center.md) |
| 模型训练与推理 | [主程序](src/finance_analysis/quant/pipeline/service.py) · [Qlib Worker](qlib_worker) | [量化研究](docs/quant-research.md) |
| 账户与策略 | [股票持仓](src/finance_analysis/portfolio) · [股票策略](src/finance_analysis/stock_strategies) · [合约执行](src/finance_analysis/crypto_strategy/execution.py) | [记账与估值](docs/holdings-portfolio-risk.md) · [策略绩效](docs/strategy-performance.md) · [交易进程](docs/trader.md) |
| 定时任务与发布 | [Celery Beat 注册表](src/finance_analysis/tasks/celery/schedule/definitions.py) · [部署脚本](scripts/deploy.py) | [部署流程](docs/deployment.md) |

PostgreSQL 保存业务记录。Redis 承载任务队列、行情缓存与进程心跳。Streamer 采集实时行情，Trader 独立运行交易协程，两者分别选举主实例。[Demo](docs/binance-paper-trade.md) 和 [Live](docs/binance-live-trade.md) 分别配置密钥、开关和策略。

## 本地开发

主应用使用 Python 3.13 和 uv，前端使用 [package.json](web/package.json) 指定的 pnpm。准备独立的 PostgreSQL 16 和 Redis 7，按 [.env.example](.env.example) 设置本地连接和密钥。应用首次初始化数据库时会执行[迁移与种子写入](docs/MIGRATIONS.md)。

```bash
uv sync --frozen
uv run finance-analysis
```

在另一终端进入 `web`，执行 `pnpm install --frozen-lockfile` 和 `pnpm run dev`。Vite 默认代理到本地 8000 端口。服务端读取 `SERVER_HOST` 和 `SERVER_PORT`，健康检查为 `GET /status`。上述命令只启动 API 和前端。后台组件的启动参数和队列见 [开发 Compose](docker-compose.dev.yml)。

## 验证

先将 `DATABASE_URL`、`REDIS_URL` 和 `REALTIME_REDIS_URL` 指向隔离测试实例。依赖额外 PostgreSQL 测试库的用例会按各自环境变量决定是否跳过。

```bash
uv run --frozen ./scripts/ci_gate.sh
uv sync --project qlib_worker --frozen
uv run --project qlib_worker --frozen pytest qlib_worker/tests -q
cd web
pnpm run lint
pnpm run test
pnpm run build
pnpm run test:smoke
```

Qlib 使用独立 Python 3.12 环境和文件工件，部署时不传业务数据库凭据。浏览器测试自行启动 4173 和 51873 两个本地端口，端口占用时直接失败。更多约定见[仓库指南](AGENTS.md)。
