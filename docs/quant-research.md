# Qlib quant research

The quant module keeps PostgreSQL as its source of truth. It reads canonical <!-- pragma: allowlist secret -->
`instrument` and canonical forward-adjusted `stock_daily` rows, exports immutable
training snapshots or task-owned temporary prediction inputs below `QUANT_ARTIFACT_ROOT`,
and sends only artifact URIs and versioned
configuration to the Qlib worker.

## Runtime

The application requires Python 3.13. Qlib 0.9.7 has no CPython 3.13 wheel, so
`qlib-worker` uses Python 3.12, `pyqlib==0.9.7`, and its own `pyproject.toml`
and `uv.lock`. The main Python 3.13 environment does not install Qlib,
LightGBM, or scikit-learn. Both environments share only `./data/quant` and the
Redis Celery broker/backend. PostgreSQL remains the only business database and <!-- pragma: allowlist secret -->
the Qlib worker receives no database credentials or application source mount.

The worker remains pinned to `linux/amd64` because this Qlib release has not
been validated by this project on ARM64. Docker Desktop uses emulation on Apple
Silicon while x86_64 production hosts run it natively.

```bash
uv sync
docker compose -f docker-compose.dev.yml up --build postgres redis qlib-worker server worker beat web
```

Apply the schema with the normal application bootstrap or explicitly:

```bash
uv run alembic upgrade head
```

For a genuinely empty database, Alembic creates the current ORM metadata and
stamps the single head. Existing databases run the migration chain normally.

## Celery workflow

The main worker consumes `celery,alerts,analysis,ingestion,maintenance`; it
never consumes `qlib`. The isolated worker consumes only `qlib` with
concurrency 1, prefetch 1, and one task per child process. Every Qlib task calls
`qlib.init()` for its dataset and process replacement prevents provider/cache
state from leaking into the next task.

Training dispatches `qlib.model.train` and links either
`quant.model.train.finalize` or `quant.model.train.failed` on the `analysis`
queue. Daily prediction dispatches a single `qlib.daily.predict` task with both
production model artifacts. The worker initializes Qlib and loads Alpha158 once,
then scores Cross Section and Time Series against the same feature matrix.
`quant.daily.finalize` performs signal fusion, ranking, target-portfolio
construction, and PostgreSQL persistence. <!-- pragma: allowlist secret --> A failed Qlib task never writes a
partial signal/portfolio set. Main workers never wait synchronously for Qlib.
Single-model `qlib.model.predict` remains available for isolated tests; the
scheduled pipeline does not use it.

## Model targets

Model type owns production target semantics. Administrators cannot override
benchmark or excess-return flags when creating a run.

| Model | Task | Label |
| --- | --- | --- |
| `cross_section_lgbm` | regression | T+1 open → T+5 close excess return versus the market benchmark |
| `time_series_lgbm` | classification | T+1 open → T+5 close absolute return `> 0` |

Both models use a fixed 5-session horizon, T+1 open entry, and T+5 close exit.
Administrators cannot set `prediction_horizon` on create-run. Daily prediction
refuses production models whose stored `target_config` does not match this
contract, including legacy time-series excess-return runs and any run whose
`prediction_horizon` is not 5. Retrain and publish those models on the current
5-session contract before enabling daily inference.

Time-series `predict_proba` is a directional score from a `class_weight="balanced"`
classifier, not a calibrated probability of an up move.

## Metrics

Cross-section evaluation uses daily Rank IC statistics, not a pooled global
Rank IC as the headline number:

- primary: `daily_rank_ic_mean`, `icir`, `top5_excess_return_pct`,
  `top10_excess_return_pct`, `rank_ic_positive_day_ratio`
- auxiliary: global `ic` / `rank_ic`, `mae`, `rmse`
- lightweight overlapping OOS TopK stats from walk-forward test predictions:
  `top5_oos_return_pct` / `top10_oos_return_pct` and
  `top5_positive_period_ratio` / `top10_positive_period_ratio`. Each test date
  selects TopK by prediction and records that date's 5-day forward-return
  label. The metrics are the mean and positive-period ratio across OOS dates.
  When test windows overlap, the latest test fold supplies the entire cross-section
  for that date in both the combined statistics and `test_predictions.parquet`.
  Per-fold diagnostics retain their original test windows.
  `metrics.assumptions` records `prediction_horizon=5` and `periods_overlap=true`.
  Adjacent labels overlap, so these are not portfolio returns, Sharpe, drawdown,
  turnover, or a backtest.

Time-series evaluation uses classification metrics: ROC AUC, balanced accuracy,
precision, recall, F1, Brier score, and directional hit rate. A fold with a
single class records `roc_auc=null` and a warning instead of failing training.

The committed production model retrains on the last fold's train+validation
window using `median(fold best_iteration_)` as `n_estimators`. Metadata stores
`fold_best_iterations` and `final_n_estimators`.

## Signal fusion, market regime, and portfolio

`SignalFusion` ranks names:

```text
final_score = cs_score * 0.60 + ts_score * 0.40 - risk_penalty
```

Market regime and market score remain in `score_components` for explanation.
They do not multiply alpha scores. Regime only sets `max_equity_exposure` for
`PortfolioBuilder`.

The exposure curve is unchanged. `risk_off` still allows a small book (about
10% at score 0, rising with the curve to 80% at score 1). There is no hidden
zero-exposure gate.

`buy_top_k=5` is a floor. When `max_equity_exposure / single_stock_max_weight`
needs more names, the builder selects enough buy-eligible names to make the
exposure reachable without breaking the 8% single-stock cap. Weights are always
equal. If too few eligible names exist, exposure is capped and a warning is
recorded. There is no `score_weight` path.

New daily results use `model_version=batch-<execution UUID>`. The execution freezes the
market, trade date, universe and paired model release. Regime, signals and portfolio
commit in one transaction; a duplicate callback returns the existing portfolio.
Lineage is kept once in `portfolio_recommendation.summary.lineage`, not on every signal.
Legacy versions remain readable. Rankings have no implicit 200-row cap.

## Daily prediction lookback

Alpha158 rolling windows in this project are `[5, 10, 20, 30, 60]` sessions.
Daily prediction datasets therefore use 80 trading sessions (60 plus a 20-session
buffer), counted on the market calendar rather than 500 calendar days. Regime
and liquidity research still load a longer history because those rules need at
least 61 sessions of benchmark and member bars.

Empirical Alpha158 comparisons on a synthetic Qlib dataset confirmed that
features on the target trade date match a 500-calendar-day window once the
exported history covers those 80 sessions. Shorter calendar windows that still
contain 80 sessions also match; the old 500-day pad was not required by the
feature expressions.

## VWAP proxy

Dataset VWAP binaries are an HLC3 estimate, `(high + low + close) / 3`, not
`amount / volume`. Provider amount quality is not trusted, so this proxy is an
intentional design. Do not replace it with turnover-implied VWAP. Source
revision still hashes the stored OHLCV, this VWAP proxy, and the daily
provider.

## Business workflow

1. Explicit daily sync maintains stock **and benchmark** history. Quant reads DB only.
   A daily run loads the longer research window once, slices an 80-session inference
   input from that frame and computes both models from one shared Alpha158 matrix.
   Non-session/pre-close scheduled requests skip; missing data fails visibly without
   replacing the last successful result. Retry after upstream data synchronization.
2. Administrators open **量化研究 → 模型管理 → 创建训练实验**, select a multi-year history
   range and run preflight. Admission reserves 60 warm-up sessions, mature 5-session
   labels, purge/embargo and a complete 3-year/3-month/3-month initial fold. A
   label requires a finite positive T close, T+1 open and T+5 close. Missing
   signal-day bars exclude that sample even when lagged features are available.
   At least the configured universe coverage must have 90% mature labels. The preparation
   task repeats this check and exports only those eligible stocks, alongside the
   required benchmarks. The stock list participates in the dataset reuse key.
   An 80-session prediction window cannot train a model. Generic dataset builds
   record the eligible symbols separately from the raw instrument count. Dataset
   listing, manual model creation and dispatch check these symbols against the
   current universe. Older snapshots without that report are checked in place
   using their frozen prices and benchmarks, without rewriting the files.
   The API keeps the original `symbol_count`. Its `training_eligible_count` and
   `universe_coverage_ratio` count only current members with sufficient labels,
   or return null if the artifact cannot be assessed. The main worker passes this
   set as `training_symbols` to Qlib so sparse or retired names cannot re-enter
   through a larger frozen dataset. Daily inference uses its own input universe.
3. One immutable training input serves both model runs. Training is asynchronous;
   the tracked task completes only after the DB callback, not at dispatch. Calendar
   reindexing ensures a missing stock session does not shift the label horizon.
   The model table exposes actual final fit cutoff; current-membership historical
   evaluation explicitly warns about survivorship bias.
4. Review candidates and publish both models atomically as one release. Rollback
   creates a new release referencing an earlier pair. Any model referenced by release
   history is protected from deletion. Training never automatically publishes.
5. Scheduled daily inference freezes the active release and universe. A partial unique
   index rejects overlapping runs for a market/date. Successful reruns create separate
   immutable batches. Task retries do not duplicate a completed batch.

The ordinary page contains overview, signals and portfolio; model administration is
admin-only and the dataset tab is removed. The old dataset URL redirects to model
management (ordinary users return to overview). Low-level dataset APIs remain admin-only
for maintenance. Signals support sorting, filtering and export; API errors are not empty results.

### Storage and cleanup

- Persistent: canonical DB daily bars; reusable training Qlib binaries and manifest;
  model artifacts/metrics; releases; small execution records; formal result batches.
- Temporary: `quant://temporary/<execution UUID>` inference handoffs, no dataset DB row
  and no CSV copy. The main worker exports through a `TemporaryDirectory`, then hands
  off the existing Qlib format. The Qlib worker moves the input into its own
  `TemporaryDirectory` while holding the handoff's POSIX lease; success and exceptions
  both clean the working files and handoff directory. Persistent training inputs are
  never adopted or deleted. Successful/failed callbacks also reclaim leftover handoffs.
  Cleanup I/O errors are logged without replacing a valid prediction or its original
  failure; the released lease allows startup/maintenance cleanup to retry later.
- Every daily-task start first runs the existing cleanup routine; filesystem cleanup
  errors do not prevent the new prediction. Maintenance still runs every 6h as a fallback
  for hard kills, lost callbacks and other interrupted work. Worker heartbeats refresh
  every 30s. Cleanup skips live readers, fences tasks with no heartbeat for 24h, and
  rejects late publication. Completed/failed inputs are reclaimed immediately when
  encountered, with no diagnostic retention delay. Unknown directories and all training
  evidence are excluded from automatic deletion.
- `uv run python scripts/quant_cleanup.py` previews cleanup; `--apply-temporary` applies
  it. `--legacy-inventory` lists old snapshots and model references for review only.
  Migration 0081 does **not** delete old snapshots or artifacts. Never infer disposable
  status from the date range alone.
- Migration 0081 adds execution/release tables and pairs compatible existing production
  runs. An incomplete existing pair requires manual review/publication. Deploy main and
  Qlib workers together after draining in-flight work; old artifacts/results stay readable.

Training is on demand, independent of daily inference. Schedule definitions are the
source of truth for CN/US daily timing and cleanup frequency.

Training preflight, dataset export and daily inference check the requested date
range against the market's exchange sessions. Weekends and exchange holidays need
no rows. Each required benchmark must cover the expected sessions. A missing
market session or a non-session bar stops preparation so that T+5 still refers
to the fifth exchange session. Individual stock gaps remain NaN in the binary
input. Before a saved dataset is used for new training, its `calendars/day.txt`
must contain those sessions once each, in order. This check leaves existing
artifacts and published models unchanged.

Each market has exactly one supported quant universe. Clients select only the
market: `US` resolves to `us_quant` and `CN` resolves to `cn_quant`. These are
the only supported Quant universes; Universe CRUD, custom universes, and
Watchlist merging are not supported. Codes are resolved from the database's
`Universe` / `UniverseInclude` / `UniverseMember` records through
`get_universe_codes()` and `UniverseResolver`; there are no runtime static
constituent lists or legacy `quant_universe_member` compatibility tables.
Stock readiness remains DB-only. Daily persistence is independently scoped to
CN CSI300/500/1000 + `cn_index_etf`, and US S&P500 + `us_index_etf`;
CSI2000, Nasdaq100 and other strategy dependencies do not expand it.
Market benchmark dependencies come only from the fixed market configuration.
Quant has no sector regime model, sector score, sector ranking, or sector
portfolio cap.

Exports contain `calendars/day.txt`, `instruments/all.txt`, Qlib float32 binary
feature files, `manifest.json`, and `validation.json`. New exports do not duplicate
OHLC history as CSV; Worker labels read the same bins. Legacy CSV artifacts remain readable.
Benchmark ETFs remain in the exported source so labels and regime features can
use them, but Qlib `Alpha158` loads only `manifest.symbols`, the fixed stock
universe. They never participate in model training, prediction, or
cross-sectional ranking. The label benchmark is `SPY.US` for the US universe
and `510300.SH` for the CN universe; `QQQ.US` and `159915.SZ` remain
style/regime benchmarks.

Daily market regime scoring is an explicit weighted rules model. For China,
`510300.SH` supplies CSI 300 trend, momentum, volatility, and drawdown inputs;
`159915.SZ` contributes only its 20-day relative performance versus the CSI
300 as a growth-style/risk-appetite input. The other inputs are CSI 300 member
breadth. Each persisted `market_regime_snapshot.features.score_breakdown`
contains raw values, normalized component scores, weights, and contributions.
Legacy snapshots without that nested object remain readable. Maximum equity
exposure is linearly interpolated from the configured score/exposure curve
rather than selected from three regime buckets.
Both trainable models build their training and prediction matrices exclusively
with Qlib `Alpha158`. Dataset exports do not contain custom feature panels, and
news or structured events are not uploaded, scored, joined into model inputs,
or fused into daily signals. Quant does not retain event tables or prediction
staging rows: Qlib prediction payloads flow directly into signal fusion and
`model_signal`.
Production models whose stored `feature_config` still contains legacy keys
such as `ablation` are rejected before daily fan-out. After upgrading from a
custom-feature release, retrain and publish both daily models with
`{"base": "Alpha158"}` before enabling the scheduled pipeline.
`stock_daily` is the canonical forward-adjusted daily source. Dataset export,
training, research, and prediction read its OHLC values directly and never
apply a second adjustment. Volume and amount retain provider units. The stable
dataset source revision hashes the stored OHLCV, VWAP proxy, and daily provider, so a
historical price correction invalidates the old dataset key. The canonical Qlib input
and Qlib OHLC/VWAP binaries use the same price units; Qlib `factor.day.bin` is
always the neutral value `1.0` to prevent downstream double adjustment.

Daily inference and production training require at least 90% of the fixed
Universe by default. `QUANT_MIN_UNIVERSE_COVERAGE` can raise or lower this
threshold within `(0, 1]`. Falling below it fails before Qlib prediction or
training instead of producing rankings from a misleadingly small subset.

Legacy dataset artifacts are not relabeled. Models trained before the canonical
daily-price change should be rebuilt before publication.

The daily pipeline calculates only the temporary liquidity, data-sufficiency,
close-price, and volatility-risk context needed by signal fusion and portfolio
selection. That context travels in the Celery callback payload and is not
persisted. It is not a model feature panel; `daily_feature_snapshot` has been
removed.

`PortfolioBuilder` produces a model target portfolio. It does not read user
holdings and does not emit increase/reduce/sell or current-weight deltas. The
persisted items contain rank, target weight, final score, signal, reasons, and
applied constraints. Allocation is bounded by market-regime exposure,
single-stock weight, data sufficiency, and liquidity.

Model runs use expanding time-ordered walk-forward folds. The prediction
horizon is purged before validation/test data and the configured embargo is
applied in trading sessions. Every fold is trained and evaluated independently;
the committed model is retrained on the last fold's train+validation window.
Artifacts are written under
`models/{model_key}/{model_version}/{model_run_id}` through a temporary
directory, digested, validated, and atomically renamed. Identical retries reuse
the committed result.

Quant ranking and target-portfolio queries read PostgreSQL directly; Quant no <!-- pragma: allowlist secret -->
longer writes a separate Redis result cache.

## Follow-up: point-in-time universe

This release does not implement historical universe membership.

`UniverseMember` is a current-time unique `(universe_id, instrument_id)` row.
`UniverseRepository.replace_members*` replaces today's constituents in place.
`UniverseResolver` and `get_universe_codes()` therefore return the live set.
Dataset export covers that live set across the whole requested history, so a
model trained on today's S&P 500 / CSI 300/500/1000 members back through the
training window has survivorship bias: names that were added later appear in
the past, and names that left the index disappear from history.

CN index members use AkShare `index_stock_cons_csindex` current CSI lists through
`AkShareIndexConstituentProvider`, an independent reference-data source. US S&P 500 / S&P MidCap 400 /
Nasdaq-100 current constituents continue to sync from Wikipedia through
`USIndexConstituentProvider`, an independent reference-data source outside the
five Market Data Providers and their registry/fallback routes. Reference sync can
update all seven universes. A failed request or empty result does not replace stored
members. Membership rows do not store effective-from / effective-to dates.

Supporting point-in-time membership would need at least:

- a membership history table or `effective_from` / `effective_to` on members
- resolver and exporter APIs that take an as-of date
- training/daily jobs that request the as-of universe for each session
- a historical constituent source; current providers do not supply one

Do not retrofit this as a large Universe rewrite until a historical data source
exists.

### 选股列表的事后收益

`GET /api/v1/quant/signals/ranking` 在每次请求时批量读取 `stock_daily` 前复权收盘价，
为每个 item 返回 `return_3d`、`return_5d`、`return_since` 和 `return_as_of`，不持久化收益。
所有收益以所查看结果的 `ModelSignal.trade_date` 当天收盘价（T0）为基准，缺少或无效则全部收益为 null，
不顺延基准、不使用过去的涨跌幅。3D / 5D 分别取 T0 之后第 3 / 5 根已存日 K 的收盘价，
计算 close(T3或T5) / close(T0) - 1；不按自然日加减，也不补齐缺失日线或跳过无效目标价格。
“至今收益”终点为 DB 中 T0 之后最新有效收盘价的日期；没有后续有效日线则为 null。
`return_as_of` 为该终点日期；没有可计算的至今收益时为 null。不同股票的终点可能不同。
当天新信号只有 T0 行情时，三项收益均为 null，页面显示 `--`。真实已实现零收益仍显示 `0.00%`。
一次批量窗口查询每股最多返回 T0..T5 加最新有效日 K（七行），不会逐股查询。

### 历史日期选择

Quant 日期选择器通过只读 `GET /api/v1/quant/dates` 获取当前市场的已存日期，
按日期倒序去重，不受历史明细接口的条数限制。`scope=dashboard` 使用市场状态与固定
Universe 信号日期的并集；`scope=signals` 使用信号日期，个股详情额外按 `code` 过滤；
`scope=portfolios` 使用目标组合日期。只有返回的日期可选，清空日期仍查看最新数据。
切换市场或页面时重新加载；加载中、空列表或请求失败时禁用日期选择。
