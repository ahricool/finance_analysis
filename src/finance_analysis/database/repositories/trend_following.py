"""Batch database access for Trend Following daily data and snapshots."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, desc, func, select

from sqlalchemy.dialects.postgresql import insert as pg_insert

from finance_analysis.trend_following.config import DEFAULT_TREND_PERIOD, TREND_PERIODS
from finance_analysis.core.time import utc_now
from finance_analysis.database.models.stock import Instrument, StockDaily
from finance_analysis.database.models.trend_following import TrendFollowingSnapshot, TrendFollowingSummary
from finance_analysis.trend_following.read_models import SCORE_COMPONENT_PATHS, score_component_expression  # pragma: allowlist secret

from finance_analysis.trend_following.box import BOX_SORT_FIELDS
from finance_analysis.trend_following.fragility import DECAY_FIELDS, baseline_offsets

SORT_FIELDS = {
    **{key: TrendFollowingSnapshot.features[key].as_float() for key in BOX_SORT_FIELDS},
    "alpha_score": TrendFollowingSnapshot.alpha_score,
    "trend_score": TrendFollowingSnapshot.trend_score,
    "rs_score": TrendFollowingSnapshot.rs_score,
    "breakout_score": TrendFollowingSnapshot.breakout_score,
    "rank": TrendFollowingSnapshot.rank,
    "trend_duration_days": TrendFollowingSnapshot.trend_duration_days,
    "fragility_score": TrendFollowingSnapshot.fragility_score,
    **{key: TrendFollowingSnapshot.features[key].as_float() for key in (
        "entry_score", "path_score", "setup_score", "weighted_r2", "weighted_slope_percentile",
        "positive_return_concentration", "atr_expansion_ratio",
        "downside_control_quality", "downside_upside_ratio",
    )},
    **{
        name: score_component_expression(TrendFollowingSnapshot.score_breakdown, path)
        for name, path in SCORE_COMPONENT_PATHS
    },
}
MEANINGFUL_STATES = {"CANDIDATE", "TRENDING", "WEAKENING", "BROKEN"}


class TrendFollowingRepository:
    def __init__(self, market: str, db_manager: Any = None, *, trend_period: int = DEFAULT_TREND_PERIOD) -> None:
        if trend_period not in TREND_PERIODS:
            raise ValueError("trend_period must be 10, 20 or 40")
        self.trend_period = trend_period
        self.market = str(market).upper()
        if self.market not in {"CN", "US"}:
            raise ValueError("Trend Following market must be CN or US")
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    def latest_daily_date(self, code: str) -> date | None:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(StockDaily.date))
                .join(Instrument, Instrument.id == StockDaily.instrument_id)
                .where(Instrument.market == self.market, Instrument.code == code)
            ).scalar_one()

    def daily_codes_on_date(self, codes: Iterable[str], trade_date: date) -> set[str]:
        selected = sorted(set(codes))
        if not selected:
            return set()
        with self.db.get_session() as session:
            return set(
                session.execute(
                    select(Instrument.code)
                    .join(StockDaily, StockDaily.instrument_id == Instrument.id)
                    .where(
                        Instrument.market == self.market,
                        Instrument.code.in_(selected),
                        StockDaily.date == trade_date,
                    )
                ).scalars()
            )

    def load_daily_history(
        self,
        codes: Iterable[str],
        trade_date: date,
        *,
        calendar_lookback_days: int,
    ) -> list[Mapping[str, Any]]:
        return list(self.iter_daily_history(codes, trade_date, calendar_lookback_days=calendar_lookback_days))

    def iter_daily_history(
        self, codes: Iterable[str], trade_date: date, *, calendar_lookback_days: int,
    ) -> Iterator[Mapping[str, Any]]:
        """Stream ordered forward-adjusted rows while the session and cursor are open."""
        selected = sorted(set(codes))
        if not selected:
            return
        start = trade_date - timedelta(days=calendar_lookback_days)
        statement = (
            select(
                Instrument.id.label("instrument_id"), Instrument.code, Instrument.name,
                StockDaily.date.label("trade_date"), StockDaily.open, StockDaily.high,
                StockDaily.low, StockDaily.close, StockDaily.volume, StockDaily.amount,
            )
            .join(StockDaily, StockDaily.instrument_id == Instrument.id)
            .where(
                Instrument.market == self.market,
                Instrument.code.in_(selected),
                StockDaily.date.between(start, trade_date),
            )
            .order_by(Instrument.code, StockDaily.date)
            .execution_options(yield_per=2048)
        )
        with self.db.get_session() as session:
            yield from session.execute(statement).mappings()

    def previous_snapshots(self, trade_date: date, codes: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Load each code's latest snapshot strictly before the requested date."""
        selected = sorted(set(codes))
        if not selected:
            return {}
        ranked = (
            select(
                TrendFollowingSnapshot.id.label("snapshot_id"),
                func.row_number()
                .over(
                    partition_by=TrendFollowingSnapshot.code,
                    order_by=desc(TrendFollowingSnapshot.trade_date),
                )
                .label("row_rank"),
            )
            .where(
                TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                TrendFollowingSnapshot.trade_date < trade_date,
                TrendFollowingSnapshot.code.in_(selected),
            )
            .subquery()
        )
        with self.db.get_session() as session:
            rows = session.execute(
                select(TrendFollowingSnapshot)
                .join(ranked, ranked.c.snapshot_id == TrendFollowingSnapshot.id)
                .where(ranked.c.row_rank == 1)
            ).scalars()
            return {row.code: self._snapshot_payload(row) for row in rows}

    def health_history(self, trade_date: date, codes: Iterable[str]) -> dict[str, dict[int, dict[str, Any]]]:
        """Select only the two market-wide baselines and features used by fragility."""
        selected = sorted(set(codes))
        if not selected:
            return {}
        model = TrendFollowingSnapshot
        offsets = baseline_offsets(self.trend_period)
        market_dates = (
            select(model.trade_date)
            .where(model.trend_period == self.trend_period, model.market == self.market, model.trade_date < trade_date)
            .distinct().order_by(model.trade_date.desc()).limit(max(offsets)).subquery()
        )
        baselines = select(
            market_dates.c.trade_date,
            func.row_number().over(order_by=market_dates.c.trade_date.desc()).label("offset"),
        ).subquery()
        fields = ("health_version", *DECAY_FIELDS.values())
        statement = (
            select(model.code, model.trade_date, baselines.c.offset, model.trend_lifecycle,
                   *(model.features[key].label(key) for key in fields))
            .join(baselines, baselines.c.trade_date == model.trade_date)
            .where(model.trend_period == self.trend_period, model.market == self.market,
                   baselines.c.offset.in_(offsets), model.code.in_(selected))
        )
        result = {}
        with self.db.get_session() as session:
            for row in session.execute(statement).mappings():
                result.setdefault(row["code"], {})[row["offset"]] = {
                    "trade_date": row["trade_date"],
                    "features": {key: row[key] for key in fields} if row["trend_lifecycle"] is not None else {},
                }
        return result

    def recent_snapshot_dates(self, *, as_of: date, days: int) -> list[date]:
        """Actual persisted snapshot sessions in ascending order, bounded by the requested cutoff."""
        model = TrendFollowingSnapshot
        with self.db.get_session() as session:
            return list(session.execute(
                select(model.trade_date).where(model.trend_period == self.trend_period, model.market == self.market, model.trade_date <= as_of)
                .distinct().order_by(model.trade_date.desc()).limit(days)
            ).scalars())[::-1]

    def breadth_counts(self, dates: list[date]) -> list[dict]:
        """One GROUP BY query, including unknown states so coverage loss remains visible."""
        model = TrendFollowingSnapshot
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(
                select(model.trade_date, model.state, func.count().label("count"))
                .where(model.trend_period == self.trend_period, model.market == self.market, model.trade_date.in_(dates), model.rank > 0)
                .group_by(model.trade_date, model.state)
            ).mappings()]

    def breadth_summaries(self, dates: list[date]) -> list[dict]:
        model = TrendFollowingSummary
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(
                select(model.trade_date, model.rankable_count, model.generated_at)
                .where(model.trend_period == self.trend_period, model.market == self.market, model.trade_date.in_(dates))
            ).mappings()]

    def transition_rows(self, dates: list[date]) -> list[dict]:
        """Reuse the bounded scalar history projection, without the obsolete Top N anchor."""
        model = TrendFollowingSnapshot
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(
                select(model.code, model.trade_date, Instrument.name, model.rank, model.state,
                       model.alpha_score, model.fragility_score)
                .join(Instrument, Instrument.id == model.instrument_id)
                .where(model.trend_period == self.trend_period, model.market == self.market, Instrument.market == self.market,
                       model.trade_date.in_(dates), model.rank > 0)
                .order_by(model.trade_date, model.code)
            ).mappings()]

    def latest_snapshot_date(self) -> date | None:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(TrendFollowingSnapshot.trade_date)).where(TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market)
            ).scalar_one()

    def snapshot_dates_between(self, start: date, end: date) -> list[date]:
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(TrendFollowingSnapshot.trade_date)
                    .where(
                        TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                        TrendFollowingSnapshot.trade_date.between(start, end),
                    )
                    .distinct()
                    .order_by(TrendFollowingSnapshot.trade_date)
                ).scalars()
            )

    def daily_dates_between(self, code: str, start: date, end: date) -> list[date]:
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(StockDaily.date)
                    .join(Instrument, Instrument.id == StockDaily.instrument_id)
                    .where(
                        Instrument.market == self.market,
                        Instrument.code == code,
                        StockDaily.date.between(start, end),
                    )
                    .order_by(StockDaily.date)
                ).scalars()
            )

    @staticmethod
    def _normalize_snapshot(item: dict[str, Any]) -> dict[str, Any]:
        """Materialize the ORM schema before either bulk INSERT path sees a record."""
        defaults = {"features": dict, "score_breakdown": dict, "reasons": list}
        record: dict[str, Any] = {}
        for column in TrendFollowingSnapshot.__table__.columns:
            name = column.name
            if name in {"id", "instrument_id", "generated_at"}:
                continue  # Repository-owned identities and timestamps are attached below.
            value = item.get(name)
            if value is None and name in defaults:
                value = defaults[name]()
            if value is None and not column.nullable:
                raise ValueError(
                    f"Trend Following snapshot code={item.get('code')!r}: required field {name!r} is missing or null"
                )
            record[name] = value
        return record

    def upsert_snapshots(self, snapshots: list[dict[str, Any]]) -> int:
        if not snapshots:
            return 0
        snapshots = [self._normalize_snapshot({**item, "trend_period": self.trend_period}) for item in snapshots]
        codes = sorted({str(item["code"]) for item in snapshots})
        with self.db.session_scope() as session:
            symbol_ids = dict(
                session.execute(
                    select(Instrument.code, Instrument.id).where(
                        Instrument.market == self.market,
                        Instrument.code.in_(codes),
                    )
                ).all()
            )
            missing = sorted(set(codes) - set(symbol_ids))
            if missing:
                raise ValueError(f"Trend Following symbols are not registered: {', '.join(missing[:10])}")
            records = []
            for item in snapshots:
                record = dict(item)
                record.update(instrument_id=symbol_ids[item["code"]], generated_at=utc_now())
                records.append(record)
            stmt = pg_insert(TrendFollowingSnapshot).values(records)
            excluded = stmt.excluded
            immutable = {"id", "market", "trend_period", "trade_date", "code"}
            session.execute(
                stmt.on_conflict_do_update(
                    constraint="uix_trend_following_market_date_code",
                    set_={
                        column.name: getattr(excluded, column.name)
                        for column in TrendFollowingSnapshot.__table__.columns
                        if column.name not in immutable
                    },
                )
            )
        self._invalidate_ranking_cache()
        return len(records)

    def replace_day(
        self,
        trade_date: date,
        snapshots: list[dict[str, Any]],
        summary: dict[str, Any],
    ) -> int:
        """Atomically replace one complete market/date snapshot set and its summary."""
        snapshots = [self._normalize_snapshot({**item, "trend_period": self.trend_period}) for item in snapshots]
        codes = sorted({str(item["code"]) for item in snapshots})
        with self.db.session_scope() as session:
            symbol_ids = (
                dict(
                    session.execute(
                        select(Instrument.code, Instrument.id).where(
                            Instrument.market == self.market,
                            Instrument.code.in_(codes),
                        )
                    ).all()
                )
                if codes
                else {}
            )
            missing = sorted(set(codes) - set(symbol_ids))
            if missing:
                raise ValueError(f"Trend Following symbols are not registered: {', '.join(missing[:10])}")

            session.execute(
                delete(TrendFollowingSnapshot).where(
                    TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                    TrendFollowingSnapshot.trade_date == trade_date,
                )
            )
            generated_at = utc_now()
            records = []
            next_snapshot_id = None
            if session.bind is not None and session.bind.dialect.name == "sqlite":
                next_snapshot_id = (
                    int(session.execute(select(func.coalesce(func.max(TrendFollowingSnapshot.id), 0))).scalar_one()) + 1
                )
            for item in snapshots:
                record = dict(item)
                record.update(instrument_id=symbol_ids[item["code"]], generated_at=generated_at)
                if next_snapshot_id is not None:
                    record["id"] = next_snapshot_id
                    next_snapshot_id += 1
                records.append(record)
            if records:
                session.execute(TrendFollowingSnapshot.__table__.insert(), records)

            session.execute(
                delete(TrendFollowingSummary).where(
                    TrendFollowingSummary.trend_period == self.trend_period, TrendFollowingSummary.market == self.market,
                    TrendFollowingSummary.trade_date == trade_date,
                )
            )
            summary_columns = {column.name for column in TrendFollowingSummary.__table__.columns}
            summary_record = {key: value for key, value in summary.items() if key in summary_columns and key != "id"}
            summary_record["generated_at"] = generated_at
            summary_record["trend_period"] = self.trend_period
            if session.bind is not None and session.bind.dialect.name == "sqlite":
                summary_record["id"] = (
                    int(session.execute(select(func.coalesce(func.max(TrendFollowingSummary.id), 0))).scalar_one()) + 1
                )
            session.execute(TrendFollowingSummary.__table__.insert().values(**summary_record))
        self._invalidate_ranking_cache()
        return len(records)

    def invalidate_from(self, trade_date: date) -> None:
        """Atomically invalidate this market's recursive state chain from a failed date."""
        with self.db.session_scope() as session:
            session.execute(
                delete(TrendFollowingSnapshot).where(
                    TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                    TrendFollowingSnapshot.trade_date >= trade_date,
                )
            )
            session.execute(
                delete(TrendFollowingSummary).where(
                    TrendFollowingSummary.trend_period == self.trend_period, TrendFollowingSummary.market == self.market,
                    TrendFollowingSummary.trade_date >= trade_date,
                )
            )

        self._invalidate_ranking_cache()

    def upsert_summary(self, summary: dict[str, Any]) -> None:
        columns = {column.name for column in TrendFollowingSummary.__table__.columns}
        record = {key: value for key, value in summary.items() if key in columns and key != "id"}
        record["generated_at"] = utc_now()
        record["trend_period"] = self.trend_period
        with self.db.session_scope() as session:
            stmt = pg_insert(TrendFollowingSummary).values(record)
            excluded = stmt.excluded
            session.execute(
                stmt.on_conflict_do_update(
                    constraint="uix_trend_following_summary_market_date",
                    set_={
                        column.name: getattr(excluded, column.name)
                        for column in TrendFollowingSummary.__table__.columns
                        if column.name not in {"id", "market", "trend_period", "trade_date"}
                    },
                )
            )

        self._invalidate_ranking_cache()

    def _invalidate_ranking_cache(self) -> None:
        # Rankings depend on prior dates too (changes and 1/3/5D ranks).
        from finance_analysis.trend_following.ranking_cache import invalidate_market

        invalidate_market(self.market)

    def latest_trade_date(self) -> date | None:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(TrendFollowingSummary.trade_date)).where(TrendFollowingSummary.trend_period == self.trend_period, TrendFollowingSummary.market == self.market)
            ).scalar_one()

    def available_trade_dates(self) -> list[date]:
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(TrendFollowingSummary.trade_date)
                    .where(TrendFollowingSummary.trend_period == self.trend_period, TrendFollowingSummary.market == self.market)
                    .order_by(desc(TrendFollowingSummary.trade_date))
                ).scalars()
            )

    def historical_composite_ranks(self, trade_date: date, codes: Iterable[str]) -> dict[str, dict[int, int]]:
        selected = sorted(set(codes))
        if not selected:
            return {}
        with self.db.get_session() as session:
            dates = list(
                session.execute(
                    select(TrendFollowingSnapshot.trade_date)
                    .where(
                        TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                        TrendFollowingSnapshot.trade_date < trade_date,
                    )
                    .distinct()
                    .order_by(desc(TrendFollowingSnapshot.trade_date))
                    .limit(5)
                ).scalars()
            )
            if not dates:
                return {}
            rows = session.execute(
                select(Instrument.code, TrendFollowingSnapshot.trade_date, TrendFollowingSnapshot.rank)
                .join(Instrument, Instrument.id == TrendFollowingSnapshot.instrument_id)
                .where(
                    TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                    Instrument.market == self.market,
                    Instrument.code.in_(selected),
                    TrendFollowingSnapshot.trade_date.in_(dates),
                    TrendFollowingSnapshot.rank.is_not(None),
                )
            ).all()
        offsets = {snapshot_date: index + 1 for index, snapshot_date in enumerate(dates)}
        result: dict[str, dict[int, int]] = {}
        for code, snapshot_date, rank in rows:
            offset = offsets[snapshot_date]
            if offset in {1, 3, 5}:
                result.setdefault(str(code), {})[offset] = int(rank)
        return result

    def previous_trade_date(self, trade_date: date) -> date | None:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(TrendFollowingSummary.trade_date)).where(
                    TrendFollowingSummary.trend_period == self.trend_period, TrendFollowingSummary.market == self.market,
                    TrendFollowingSummary.trade_date < trade_date,
                )
            ).scalar_one()

    def summary_by_date(self, trade_date: date) -> dict[str, Any] | None:
        with self.db.get_session() as session:
            row = session.execute(
                select(TrendFollowingSummary).where(
                    TrendFollowingSummary.trend_period == self.trend_period, TrendFollowingSummary.market == self.market,
                    TrendFollowingSummary.trade_date == trade_date,
                )
            ).scalar_one_or_none()
        return (
            None
            if row is None
            else {column.name: getattr(row, column.name) for column in TrendFollowingSummary.__table__.columns}
        )

    @staticmethod
    def _snapshot_payload(row: TrendFollowingSnapshot, name: str | None = None) -> dict[str, Any]:
        payload = {column.name: getattr(row, column.name) for column in TrendFollowingSnapshot.__table__.columns}
        if name is not None:
            payload["name"] = name
        payload.update({key: (payload.get("features") or {}).get(key) for key in ("entry_score", "entry_type")})
        return payload

    @staticmethod
    def _study_previous_state():
        snapshot = TrendFollowingSnapshot
        prior = snapshot.__table__.alias("study_prior")
        return select(prior.c.state).where(
            prior.c.instrument_id == snapshot.instrument_id,
            prior.c.market == snapshot.market,
            prior.c.trend_period == snapshot.trend_period,
            prior.c.trade_date < snapshot.trade_date,
        ).order_by(prior.c.trade_date.desc()).limit(1).correlate(snapshot).scalar_subquery()

    def _study_event_query(self, start_date, end_date, strategy, regime):
        from sqlalchemy import literal, union_all
        from finance_analysis.trend_following.event_study import NUMERIC_CONTEXT, STRATEGIES

        s = TrendFollowingSnapshot
        previous = self._study_previous_state()
        predicates = {
            "TREND_FOLLOWING": (s.state == "TRENDING") & previous.is_not(None) & (previous != "TRENDING"),
            "BOX_BREAKOUT": (s.features["box_state"].as_string() == "BOX_BREAKOUT")
                & s.features["box_breakout_fresh"].as_boolean().is_(True)
                & s.features["box_episode_consumed"].as_boolean().is_not(None),
            "PULLBACK_RESUME": s.features["trend_resume"].as_boolean().is_(True),
            "MEAN_REVERSION": s.features["mr_state"].as_string() == "MR_REBOUND",
        }
        from finance_analysis.trend_following.opportunities import EVENT_STRATEGIES
        # Materialize compact identities once: repeated JSONB comparisons against
        # the full historical snapshots otherwise repeatedly decompress TOAST data.
        prior_op = select(
            s.instrument_id, s.trade_date,
            s.features["opportunity_event_ids"].label("identities"),
        ).where(
            s.market == self.market, s.trend_period.in_(TREND_PERIODS), s.trade_date < end_date,
        ).cte("prior_opportunity").prefix_with("MATERIALIZED", dialect="postgresql")
        for key in EVENT_STRATEGIES:
            identity = s.features["opportunity_event_ids"][key].as_string()
            already_seen = select(prior_op.c.instrument_id).where(
                prior_op.c.instrument_id == s.instrument_id,
                prior_op.c.trade_date < s.trade_date,
                prior_op.c.identities[key].as_string() == identity,
            ).correlate(s).exists()
            predicates[key] = s.features[key].as_boolean().is_(True) & ~already_seen
        queries = []
        for key in STRATEGIES if strategy == "ALL" else (strategy,):
            query = select(
                s.market, s.trade_date, s.code, Instrument.name, literal(key).label("strategy"),
                s.state, s.market_regime, s.reference_price, s.alpha_score, s.trend_score,
                s.rs_score, s.trend_lifecycle, s.fragility_score,
                s.features["entry_type"].as_string().label("entry_type"),
                s.features["opportunities"].label("opportunities"),
                *(s.features[k].as_float().label(k) for k in NUMERIC_CONTEXT),
                func.row_number().over(partition_by=(s.code, s.trade_date), order_by=s.trend_period).label("occurrence"),
            ).join(Instrument, Instrument.id == s.instrument_id).where(
                s.trend_period.in_(TREND_PERIODS) if key in EVENT_STRATEGIES else s.trend_period == self.trend_period,
                s.market == self.market, s.trade_date.between(start_date, end_date), predicates[key],
            )
            if regime != "ALL":
                query = query.where(s.market_regime == regime)
            projected = query.subquery()
            query = select(*(c for c in projected.c if c.name != "occurrence"))
            if key in EVENT_STRATEGIES:
                query = query.where(projected.c.occurrence == 1)
            queries.append(query)
        return union_all(*queries).subquery("strategy_events")

    def event_study_events(self, start_date, end_date, strategy="ALL", regime="ALL", *, offset=0, limit=None):
        """Return only DB-filtered events; apply pagination before loading any OHLC."""
        from finance_analysis.trend_following.event_study import event_context

        events = self._study_event_query(start_date, end_date, strategy, regime)
        query = select(events).order_by(events.c.trade_date.desc(), events.c.code, events.c.strategy)
        with self.db.get_session() as session:
            count = session.scalar(select(func.count()).select_from(events)) if limit is not None else None
            if limit is not None:
                query = query.offset(offset).limit(limit)
            rows = list(session.execute(query).mappings())
        return [{
            "market": r["market"], "trade_date": r["trade_date"], "code": r["code"], "name": r["name"],
            "strategy": r["strategy"], "regime": r["market_regime"], "signal_price": r["reference_price"],
            "context": event_context(r, r["strategy"]),
        } for r in rows], count if count is not None else len(rows)

    def event_study_coverage(self, start_date, end_date):
        """One row per date/regime, never transfer universe snapshots to Python."""
        s = TrendFollowingSnapshot
        # Coverage needs predecessor availability, not predecessor features.
        # Window over the bounded date range plus one indexed prior row per
        # instrument avoids a correlated lookup for every universe/day row.
        in_range = select(s.instrument_id, s.trade_date, s.state).where(
            s.trend_period == self.trend_period, s.market == self.market, s.trade_date.between(start_date, end_date),
        ).cte("coverage_range")
        instruments = select(in_range.c.instrument_id).distinct().subquery("coverage_instruments")
        prior = s.__table__.alias("coverage_prior")
        predecessor_id = select(prior.c.id).where(
            prior.c.instrument_id == instruments.c.instrument_id, prior.c.market == self.market, prior.c.trend_period == self.trend_period,
            prior.c.trade_date < start_date,
        ).order_by(prior.c.trade_date.desc()).limit(1).correlate(instruments).scalar_subquery()
        predecessors = select(s.instrument_id, s.trade_date, s.state).join(instruments, s.id == predecessor_id)
        bounded = select(in_range).union_all(predecessors).subquery("coverage_bounded")
        states = select(
            bounded.c.instrument_id, bounded.c.trade_date,
            func.lag(bounded.c.state).over(partition_by=bounded.c.instrument_id,
                                           order_by=bounded.c.trade_date).label("previous_state"),
        ).subquery("coverage_states")
        flags = {
            "TREND_FOLLOWING": states.c.previous_state.is_not(None),
            "BOX_BREAKOUT": s.features["box_state"].as_string().is_not(None)
                & s.features["box_breakout_fresh"].as_boolean().is_not(None)
                & s.features["box_episode_consumed"].as_boolean().is_not(None),
            "PULLBACK_RESUME": s.features["trend_resume"].as_boolean().is_not(None),
            "MEAN_REVERSION": s.features["mr_state"].as_string().is_not(None),
        }
        from finance_analysis.trend_following.opportunities import EVENT_STRATEGIES
        op = s.__table__.alias("opportunity_coverage")
        flags.update({key: select(op.c.id).where(
            op.c.instrument_id == s.instrument_id, op.c.trend_period.in_(TREND_PERIODS),
            op.c.market == s.market, op.c.trade_date == s.trade_date,
            op.c.features[key].as_boolean().is_not(None),
        ).correlate(s).exists() for key in EVENT_STRATEGIES})
        query = select(
            s.trade_date, s.market_regime, func.count().label("snapshot_count"),
            *(func.count().filter(flag).label(key) for key, flag in flags.items()),
        ).join(states, (states.c.instrument_id == s.instrument_id) & (states.c.trade_date == s.trade_date)).where(
            s.trend_period == self.trend_period, s.market == self.market, s.trade_date.between(start_date, end_date),
        ).group_by(
            s.trade_date, s.market_regime,
        )
        with self.db.get_session() as session:
            return [dict(r) for r in session.execute(query).mappings()]

    def event_study_required_bars(self, pairs):
        """Exact code/date paths, deduplicated and bounded to 2,000 pairs per query."""
        from sqlalchemy import tuple_

        pairs = sorted(pairs)
        rows = []
        with self.db.get_session() as session:
            for offset in range(0, len(pairs), 2000):
                requested = pairs[offset:offset + 2000]
                # Resolve codes once per batch; predicates then use stock_daily's
                # existing (instrument_id, date) index, without a broad date product.
                ids = dict(session.execute(select(Instrument.code, Instrument.id).where(
                    Instrument.market == self.market, Instrument.code.in_({c for c, _ in requested}),
                )).all())
                keys = [(ids[c], d) for c, d in requested if c in ids]
                if not keys:
                    continue
                query = select(
                    Instrument.code, StockDaily.date, StockDaily.open, StockDaily.high,
                    StockDaily.low, StockDaily.close, StockDaily.volume,
                ).join(Instrument, Instrument.id == StockDaily.instrument_id).where(
                    tuple_(StockDaily.instrument_id, StockDaily.date).in_(keys),
                )
                rows.extend(dict(r) for r in session.execute(query).mappings())
        return rows

    def dashboard_rows(self, trade_date: date) -> list[dict]:
        """One scalar projection for ranking and lifecycle; no eager ORM joins."""
        from finance_analysis.trend_following.read_models import (
            BOOLEAN_FEATURE_FIELDS, DASHBOARD_FIELDS, NUMERIC_FEATURE_FIELDS, SCORE_COMPONENT_PATHS, STRING_FEATURE_FIELDS,
            score_component_expression,
        )

        snapshot = TrendFollowingSnapshot
        query = (
            select(
                *(getattr(snapshot, key) for key in DASHBOARD_FIELDS),
                Instrument.name,
                snapshot.features["entry_type"].as_string().label("entry_type"),
                *(snapshot.features[key].as_string().label(key) for key in STRING_FEATURE_FIELDS),
                *(snapshot.features[key].as_float().label(key) for key in NUMERIC_FEATURE_FIELDS),
                *(snapshot.features[key].as_boolean().label(key) for key in BOOLEAN_FEATURE_FIELDS),
                *(
                    score_component_expression(snapshot.score_breakdown, path).label(name)
                    for name, path in SCORE_COMPONENT_PATHS
                ),
            )
            .join(Instrument, Instrument.id == snapshot.instrument_id)
            .where(snapshot.trend_period == self.trend_period, snapshot.market == self.market, snapshot.trade_date == trade_date)
            .order_by(snapshot.rank, snapshot.code)
        )
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(query).mappings()]

    def opportunity_rows(self, trade_date):
        """Canonical Trend10 JSON only; no full Alpha breakdown or OHLC transfer."""
        s = TrendFollowingSnapshot
        with self.db.get_session() as session:
            rows = session.execute(select(s.code, Instrument.name,
                s.features["opportunities"].label("opportunities"), s.generated_at).join(
                Instrument, Instrument.id == s.instrument_id).where(
                s.market == self.market, s.trend_period.in_(TREND_PERIODS), s.trade_date == trade_date)).mappings()
            return [dict(code=r["code"], name=r["name"], generated_at=r["generated_at"],
                         features={"opportunities": r["opportunities"]}) for r in rows]

    def dashboard_state_rows(self, trade_date: date) -> list[dict]:
        """Small ordered projection for homepage changes, without feature JSON."""
        snapshot = TrendFollowingSnapshot
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(
                select(snapshot.code, snapshot.state, snapshot.rank, Instrument.name)
                .join(Instrument, Instrument.id == snapshot.instrument_id)
                .where(snapshot.trend_period == self.trend_period, snapshot.market == self.market, snapshot.trade_date == trade_date)
                .order_by(snapshot.rank, snapshot.code)
            ).mappings()]

    def change_rows(self, trade_date: date) -> list[dict]:
        snapshot = TrendFollowingSnapshot
        fields = ("code", "state", "rank", "trend_score", "rs_score", "alpha_score")
        with self.db.get_session() as session:
            return [dict(row) for row in session.execute(
                select(*(getattr(snapshot, key) for key in fields))
                .where(snapshot.trend_period == self.trend_period, snapshot.market == self.market, snapshot.trade_date == trade_date)
            ).mappings()]

    def snapshots_by_date(
        self, trade_date: date, *, sort_by: str = "alpha_score", limit: int | None = None
    ) -> list[dict]:
        column = SORT_FIELDS.get(sort_by)
        if column is None:
            raise ValueError(f"Unsupported Trend Following sort field: {sort_by}")
        order = column.asc() if sort_by == "rank" else desc(column).nulls_last()
        query = (
            select(TrendFollowingSnapshot, Instrument.name)
            .join(Instrument, Instrument.id == TrendFollowingSnapshot.instrument_id)
            .where(TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market, TrendFollowingSnapshot.trade_date == trade_date)
            .order_by(order, TrendFollowingSnapshot.code)
        )
        if limit is not None:
            query = query.limit(limit)
        with self.db.get_session() as session:
            return [self._snapshot_payload(row, str(name)) for row, name in session.execute(query).all()]

    def candidates_by_date(self, trade_date: date, *, limit: int = 100) -> list[dict]:
        with self.db.get_session() as session:
            rows = session.execute(
                select(TrendFollowingSnapshot, Instrument.name)
                .join(Instrument, Instrument.id == TrendFollowingSnapshot.instrument_id)
                .where(
                    TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
                    TrendFollowingSnapshot.trade_date == trade_date,
                    TrendFollowingSnapshot.state.in_(MEANINGFUL_STATES),
                )
                .order_by(TrendFollowingSnapshot.rank, TrendFollowingSnapshot.code)
                .limit(limit)
            ).all()
            return [self._snapshot_payload(row, str(name)) for row, name in rows]

    def snapshot_history(
        self, code: str, *, limit: int, as_of: date | None = None,
        before_trade_date: date | None = None,
    ) -> list[dict]:
        canonical = str(code).strip().upper()
        filters = [
            TrendFollowingSnapshot.trend_period == self.trend_period, TrendFollowingSnapshot.market == self.market,
            TrendFollowingSnapshot.code == canonical,
        ]
        if as_of is not None:
            filters.append(TrendFollowingSnapshot.trade_date <= as_of)
        if before_trade_date is not None:
            filters.append(TrendFollowingSnapshot.trade_date < before_trade_date)
        with self.db.get_session() as session:
            rows = session.execute(
                select(TrendFollowingSnapshot, Instrument.name)
                .join(Instrument, Instrument.id == TrendFollowingSnapshot.instrument_id)
                .where(*filters)
                .order_by(desc(TrendFollowingSnapshot.trade_date))
                .limit(limit)
            ).all()
            totals = dict(session.execute(
                select(TrendFollowingSummary.trade_date, TrendFollowingSummary.rankable_count).where(
                    TrendFollowingSummary.market == self.market,
                    TrendFollowingSummary.trend_period == self.trend_period,
                    TrendFollowingSummary.trade_date.in_([row.trade_date for row, _ in rows]),
                )
            ).all()) if rows else {}
            return [{**self._snapshot_payload(row, str(name)), "rank_total": totals.get(row.trade_date)}
                    for row, name in rows]


__all__ = ["TrendFollowingRepository"]
