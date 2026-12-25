"""Atomic daily transitions and immutable shared simulation evidence."""

from copy import deepcopy

from sqlalchemy import select, text, tuple_, union_all
from sqlalchemy.dialects.postgresql import insert

from finance_analysis.core.time import utc_now
from finance_analysis.database.models.stock_strategies import (
    StockStrategyDay,
    StockStrategyLaunch,
    StockStrategyRun,
    StockStrategyState,
)
from finance_analysis.database.models.notification import TradeAlertPreference
from finance_analysis.notification import simulation as alerts
from finance_analysis.stock_strategies.engine import initial_state, settlement_alert


def values(row):
    return {c.name: getattr(row, c.name) for c in row.__table__.columns} if row is not None else None


def query_budget(session):
    if session.get_bind().dialect.name == "postgresql":
        session.execute(text("SET LOCAL statement_timeout = '45000'"))
        session.execute(text("SET LOCAL lock_timeout = '5000'"))


def scope_delta(baseline, scope):
    """Compact per-day evidence relative to the immutable launch, never a chain of daily patches."""
    delta = {key: None for key in baseline.keys() - scope.keys()}
    for key, value in scope.items():
        original = baseline.get(key)
        if value == original:
            continue
        if isinstance(value, list):
            before, after = set(original or ()), set(value)
            delta[key] = dict(add=sorted(after - before), remove=sorted(before - after))
        elif key == "instruments":
            before = original or {}
            delta[key] = dict(
                add={c: item for c, item in value.items() if item != before.get(c)},
                remove=sorted(before.keys() - value.keys()),
            )
        else:
            delta[key] = value
    return delta


def restore_scope(baseline, delta):
    if not delta:
        return baseline
    scope = dict(baseline)
    for key, change in delta.items():
        if change is None:
            scope.pop(key, None)
        elif key == "instruments":
            items = dict(scope.get(key, {}))
            for code in change["remove"]:
                items.pop(code)
            scope[key] = {**items, **change["add"]}
        elif isinstance(change, dict) and "add" in change:
            scope[key] = sorted(set(scope.get(key, ())).difference(change["remove"]).union(change["add"]))
        else:
            scope[key] = change
    return scope


class StockStrategyRepository:
    def __init__(self, db_manager=None):
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    def launch(self, day, market, freeze):
        with self.db.session_scope() as session:
            query_budget(session)
            session.execute(
                insert(StockStrategyLaunch)
                .values(id=1, launch_date=day, universes={}, created_at=utc_now())
                .on_conflict_do_nothing(index_elements=["id"])
            )
        with self.db.session_scope() as session:
            query_budget(session)
            row = session.scalar(select(StockStrategyLaunch).where(StockStrategyLaunch.id == 1).with_for_update())
            if market not in row.universes:
                row.universes = dict(row.universes, **{market: freeze()})
            return row.launch_date, deepcopy(row.universes[market])

    def last_universe(self, market, day, baseline):
        """Reuse the actual membership of a settled day, including partial multi-account retries."""
        with self.db.get_session() as session:
            query_budget(session)
            model = StockStrategyDay
            row = session.execute(
                select(model.trade_date, model.payload["scope_delta"])
                .where(model.market == market, model.trade_date <= day)
                .order_by(model.trade_date.desc(), model.created_at.desc())
                .limit(1)
            ).first()
            return (row[0], restore_scope(baseline, row[1])) if row else (None, baseline)

    def pin_daily_scope(self, market, day, baseline, resolve):
        """Keep one in-flight scope per market until a successful day can supply its own evidence."""
        last_day, previous = self.last_universe(market, day, baseline)
        if last_day == day:
            return previous
        key = f"latest_scope_{market}"
        with self.db.session_scope() as session:
            query_budget(session)
            row = session.scalar(select(StockStrategyLaunch).where(StockStrategyLaunch.id == 1).with_for_update())
            saved = row.universes.get(key)
            if saved and saved["day"] == day.isoformat():
                return restore_scope(baseline, saved["delta"])
            scope = resolve()
            if scope.get("observed_date", "") > day.isoformat():
                if last_day is None:
                    return None
                scope = previous
            # Older catch-up runs must never displace a later in-flight observation.
            if not saved or saved["day"] < day.isoformat():
                record = dict(day=day.isoformat(), delta=scope_delta(baseline, scope))
                row.universes = {**row.universes, key: record}
            return scope

    def initialize(self, spec, market, start):
        with self.db.session_scope() as session:
            query_budget(session)
            session.execute(
                insert(StockStrategyState)
                .values(
                    strategy_key=spec.key,
                    version=spec.version,
                    market=market,
                    start_date=start,
                    payload=initial_state(),
                    updated_at=utc_now(),
                )
                .on_conflict_do_nothing(index_elements=["strategy_key", "version", "market"])
            )

    def state(self, spec, market):
        with self.db.get_session() as session:
            query_budget(session)
            return values(session.get(StockStrategyState, (spec.key, spec.version, market)))

    def settle(self, spec, market, day, previous_day, calculate):
        """Never skip a session; state, ledger, metrics and success share one commit."""
        with self.db.session_scope() as session:
            query_budget(session)
            row = session.scalar(
                select(StockStrategyState)
                .where(
                    StockStrategyState.strategy_key == spec.key,
                    StockStrategyState.version == spec.version,
                    StockStrategyState.market == market,
                )
                .with_for_update()
            )
            if row.last_date and row.last_date >= day:
                return None
            if row.last_date != previous_day:
                raise ValueError("模拟账本不能跨过未结算交易日")
            if day < row.start_date:
                raise ValueError("不能在统一启动日期前回填模拟收益")
            state, snapshot = calculate(deepcopy(row.payload))
            row.payload, row.last_date, row.updated_at = state, day, utc_now()
            session.add(
                StockStrategyDay(strategy_key=spec.key, version=spec.version, market=market, trade_date=day, **snapshot)
            )
            self._attempt(session, spec, market, day, "success", None)
            message = None
            if snapshot["payload"]["fills"] and session.get(TradeAlertPreference, f"stock:{market}:{spec.key}"):
                message = alerts.record(session, *settlement_alert(spec, market, day, snapshot))
        alerts.push(message)
        return snapshot

    def _attempt(self, session, spec, market, day, status, reason):
        row = session.get(StockStrategyRun, (spec.key, spec.version, market, day))
        if row and row.status == "success":
            return
        if row:
            row.status, row.reason, row.updated_at = status, reason, utc_now()
            row.attempts += 1
        else:
            session.add(
                StockStrategyRun(
                    strategy_key=spec.key,
                    version=spec.version,
                    market=market,
                    trade_date=day,
                    status=status,
                    reason=reason,
                    attempts=1,
                    updated_at=utc_now(),
                )
            )

    def attempt(self, spec, market, day, status, reason):
        with self.db.session_scope() as session:
            query_budget(session)
            self._attempt(session, spec, market, day, status, reason)

    @staticmethod
    def _recent_query(model, specs, market, limit, *fields):
        # Each branch reads one account's composite PK backwards. Bound the rows
        # before UNION ALL, including when an old version has a much longer history.
        branches = []
        for spec in specs:
            query = (
                select(*fields)
                .where(model.strategy_key == spec.key, model.version == spec.version, model.market == market)
                .order_by(model.trade_date.desc())
                .limit(limit)
            )
            branches.append(select(query.subquery()))
        return union_all(*branches)

    def overview(self, specs, market):
        day, run, state = StockStrategyDay, StockStrategyRun, StockStrategyState
        if not specs:
            return {}
        with self.db.get_session() as session:
            query_budget(session)
            days = {
                r.strategy_key: dict(r)
                for r in session.execute(self._recent_query(day, specs, market, 1, day)).mappings()
            }
            runs = {
                r.strategy_key: dict(r)
                for r in session.execute(self._recent_query(run, specs, market, 1, run)).mappings()
            }
            starts = dict(
                session.execute(
                    select(state.strategy_key, state.start_date).where(
                        state.market == market,
                        tuple_(state.strategy_key, state.version).in_([(s.key, s.version) for s in specs]),
                    )
                ).all()
            )
            return {s.key: (days.get(s.key), runs.get(s.key), starts.get(s.key)) for s in specs}

    def recent_fills(self, specs, market):
        day = StockStrategyDay
        result = {s.key: [] for s in specs}
        if not specs:
            return result
        query = self._recent_query(
            day, specs, market, 20, day.strategy_key, day.trade_date, day.payload["fills"].label("fills")
        ).subquery()
        with self.db.get_session() as session:
            query_budget(session)
            for key, trade_date, fills in session.execute(select(query).order_by(query.c.trade_date.desc())):
                # Preserve the original sell-before-buy order within each settlement.
                remaining = 10 - len(result[key])
                result[key].extend(dict(f, trade_date=trade_date) for f in (fills or [])[:remaining])
        return result

    def latest(self, spec, market, *, include_universe=False):
        with self.db.get_session() as session:
            query_budget(session)
            criteria = (
                StockStrategyDay.strategy_key == spec.key,
                StockStrategyDay.version == spec.version,
                StockStrategyDay.market == market,
            )
            snapshot = session.scalar(
                select(StockStrategyDay).where(*criteria).order_by(StockStrategyDay.trade_date.desc()).limit(1)
            )
            attempt = session.scalar(
                select(StockStrategyRun)
                .where(
                    StockStrategyRun.strategy_key == spec.key,
                    StockStrategyRun.version == spec.version,
                    StockStrategyRun.market == market,
                )
                .order_by(StockStrategyRun.trade_date.desc())
                .limit(1)
            )
            launch = session.get(StockStrategyLaunch, 1) if include_universe else None
            universe = (launch.universes or {}).get(market) if launch else None
            if universe and snapshot:
                universe = restore_scope(universe, snapshot.payload.get("scope_delta"))
            return (
                values(snapshot),
                values(attempt),
                values(session.get(StockStrategyState, (spec.key, spec.version, market))),
                universe,
            )

    def history(self, spec, market, *, before=None, limit=100):
        with self.db.get_session() as session:
            query_budget(session)
            query = select(StockStrategyDay).where(
                StockStrategyDay.strategy_key == spec.key,
                StockStrategyDay.version == spec.version,
                StockStrategyDay.market == market,
            )
            if before:
                query = query.where(StockStrategyDay.trade_date < before)
            rows = list(session.scalars(query.order_by(StockStrategyDay.trade_date.desc()).limit(limit)))
            return [values(row) for row in rows]

    def curve(self, spec, market):
        """Only compact stored metrics; never recompute historical performance on GET."""
        columns = (
            "trade_date",
            "nav",
            "daily_return",
            "total_return",
            "cagr",
            "max_drawdown",
            "drawdown",
            "exposure",
            "benchmark_return",
        )
        with self.db.get_session() as session:
            query_budget(session)
            return [
                dict(r._mapping)
                for r in session.execute(
                    select(
                        *(getattr(StockStrategyDay, key) for key in columns),
                    )
                    .where(
                        StockStrategyDay.strategy_key == spec.key,
                        StockStrategyDay.version == spec.version,
                        StockStrategyDay.market == market,
                    )
                    .order_by(StockStrategyDay.trade_date)
                )
            ]

    def daily_groups(self, codes, start, end):
        """Stream scalar columns per instrument; never materialize a million ORM objects."""
        from itertools import groupby
        from finance_analysis.database.models.stock import Instrument, StockDaily

        fields = ("date", "open", "high", "low", "close", "volume", "amount")
        query = (
            select(Instrument.code, *(getattr(StockDaily, k) for k in fields))
            .join(
                StockDaily,
                StockDaily.instrument_id == Instrument.id,
            )
            .where(Instrument.code.in_(codes), StockDaily.date >= start, StockDaily.date <= end)
            .order_by(
                StockDaily.instrument_id,
                StockDaily.date,
            )
            .execution_options(yield_per=10000)
        )
        with self.db.get_session() as session:
            query_budget(session)
            for code, rows in groupby(session.execute(query).mappings(), key=lambda r: r["code"]):
                yield code, [{k: row[k] for k in fields} for row in rows]

    def market_context(self, market, day):
        from finance_analysis.database.models.etf_rotation import ETFMarketRotationSnapshot
        from finance_analysis.database.models.trend_following import TrendFollowingSnapshot, TrendFollowingSummary

        with self.db.get_session() as session:
            query_budget(session)
            regimes = {
                r.trend_period: dict(
                    regime=r.market_regime,
                    score=r.market_score,
                    coverage=r.data_coverage,
                    generated_at=r.generated_at.isoformat(),
                )
                for r in session.scalars(
                    select(TrendFollowingSummary).where(
                        TrendFollowingSummary.market == market,
                        TrendFollowingSummary.trade_date == day,
                        TrendFollowingSummary.trend_period.in_((10, 40)),
                    )
                )
                if r.data_coverage >= 0.98
            }
            etf = session.scalar(
                select(ETFMarketRotationSnapshot).where(
                    ETFMarketRotationSnapshot.market == market, ETFMarketRotationSnapshot.trade_date == day
                )
            )
            trend40 = {
                r.code: dict(
                    trend_score=r.trend_score,
                    rs_score=r.rs_score,
                    path_score=r.path_score,
                    trend_candidate=r.trend_candidate,
                )
                for r in session.execute(
                    select(
                        TrendFollowingSnapshot.code,
                        TrendFollowingSnapshot.trend_score,
                        TrendFollowingSnapshot.rs_score,
                        TrendFollowingSnapshot.features["path_score"].label("path_score"),
                        TrendFollowingSnapshot.features["trend_candidate"].label("trend_candidate"),
                    ).where(
                        TrendFollowingSnapshot.market == market,
                        TrendFollowingSnapshot.trade_date == day,
                        TrendFollowingSnapshot.trend_period == 40,
                    )
                )
            }
            return regimes, etf.regime if etf else None, etf.generated_at.isoformat() if etf else None, trend40

    def anchor_prices(self, codes, dates):
        """Small exact-date bridge for suspended holdings older than the warmup window."""
        from finance_analysis.database.models.stock import Instrument, StockDaily

        with self.db.get_session() as session:
            query_budget(session)
            return list(
                session.execute(
                    select(Instrument.code, StockDaily.date, StockDaily.close)
                    .join(
                        StockDaily,
                        StockDaily.instrument_id == Instrument.id,
                    )
                    .where(Instrument.code.in_(codes), StockDaily.date.in_(dates))
                )
            )
