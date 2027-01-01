# -*- coding: utf-8 -*-
"""Repositories for canonical symbols and historical market data."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Any, Iterable, Optional, Sequence

from sqlalchemy import and_, case, delete, desc, func, literal_column, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from finance_analysis.core.time import utc_now
from finance_analysis.database.models.stock import (
    SUPPORTED_MARKETS,
    Instrument,
    StockDaily,
    validate_instrument_code,
)

_CJK_CHARACTER = r"\u3400-\u9fff"


def _normalize_security_name(value: str | None) -> str:
    """Normalize provider names without damaging meaningful English spaces."""
    name = " ".join(str(value or "").strip().split())
    if not name:
        return ""
    return re.sub(rf"(?<=[{_CJK_CHARACTER}])\s+(?=[{_CJK_CHARACTER}])", "", name)


def _escape_like_pattern(value: str) -> str:
    """Escape ``\\``, ``%`` and ``_`` so user input is matched literally in LIKE."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(frozen=True)
class UpsertStats:
    inserted_rows: int = 0
    updated_rows: int = 0
    deleted_rows: int = 0

    @property
    def affected_rows(self) -> int:
        return self.inserted_rows + self.updated_rows


class InstrumentRepository:
    def __init__(self, db_manager=None):
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    def get_by_code(self, code: str) -> Optional[Instrument]:
        canonical = str(code or "").strip().upper()
        with self.db.get_session() as session:
            row = session.execute(select(Instrument).where(Instrument.code == canonical)).scalar_one_or_none()
            if row is not None:
                session.expunge(row)
            return row

    def get_by_codes(self, codes: Iterable[str]) -> dict[str, Instrument]:
        """Resolve a batch of canonical identities in one query."""
        canonical_codes = sorted({str(code).strip().upper() for code in codes if str(code).strip()})
        if not canonical_codes:
            return {}
        with self.db.get_session() as session:
            rows = session.execute(select(Instrument).where(Instrument.code.in_(canonical_codes))).scalars().all()
            for row in rows:
                session.expunge(row)
            return {row.code: row for row in rows}

    def names_by_codes(self, codes: Iterable[str]) -> dict[str, str]:
        """Return persisted names for canonical codes in one bounded query."""
        codes = tuple(codes)
        if not codes:
            return {}
        with self.db.get_session() as session:
            return self.names_in_session(session, codes)

    @staticmethod
    def names_in_session(session, codes: Iterable[str]) -> dict[str, str]:
        canonical_codes = sorted({str(code or "").strip().upper() for code in codes if str(code or "").strip()})
        if not canonical_codes:
            return {}
        rows = session.execute(select(Instrument.code, Instrument.name).where(Instrument.code.in_(canonical_codes)))
        return {str(code): normalized for code, name in rows if (normalized := _normalize_security_name(name))}

    def existing_codes(self, codes: Iterable[str]) -> set[str]:
        canonical_codes = sorted({str(code).strip().upper() for code in codes if str(code).strip()})
        if not canonical_codes:
            return set()
        with self.db.get_session() as session:
            return set(session.execute(select(Instrument.code).where(Instrument.code.in_(canonical_codes))).scalars())

    def list_enabled_daily_symbols(self, market: str) -> list[Instrument]:
        return self.list_enabled_symbols(market)

    def list_enabled_daily_by_codes(self, market: str, codes: Iterable[str]) -> list[Instrument]:
        normalized = str(market).upper()
        canonical_codes = sorted({validate_instrument_code(normalized, code) for code in codes})
        if not canonical_codes:
            return []
        with self.db.get_session() as session:
            rows = (
                session.execute(
                    select(Instrument)
                    .where(
                        Instrument.market == normalized,
                        Instrument.code.in_(canonical_codes),
                        Instrument.listing_status == "ACTIVE",
                    )
                    .order_by(Instrument.code)
                )
                .scalars()
                .all()
            )
            for row in rows:
                session.expunge(row)
            return list(rows)

    def list_enabled_symbols(self, market: str) -> list[Instrument]:
        normalized = str(market).upper()
        with self.db.get_session() as session:
            rows = (
                session.execute(
                    select(Instrument)
                    .where(Instrument.market == normalized, Instrument.listing_status == "ACTIVE")
                    .order_by(Instrument.code)
                )
                .scalars()
                .all()
            )
            for row in rows:
                session.expunge(row)
            return list(rows)

    def search_instruments(
        self,
        keyword: str,
        *,
        markets: Sequence[str] | None = None,
        listing_status: str = "ACTIVE",
        limit: int = 20,
    ) -> list[Instrument]:
        """Search ACTIVE instruments by exact code, prefix, then name contains."""
        needle = str(keyword or "").strip()
        if not needle:
            return []
        allowed_markets = tuple(
            str(market).strip().upper()
            for market in (markets if markets is not None else SUPPORTED_MARKETS)
            if str(market).strip().upper() in SUPPORTED_MARKETS
        )
        if not allowed_markets:
            return []
        status = str(listing_status or "ACTIVE").strip().upper() or "ACTIVE"
        bound = max(1, min(int(limit), 50))
        needle_upper = needle.upper()
        escaped = _escape_like_pattern(needle)
        prefix_pattern = f"{escaped}%"
        contains_pattern = f"%{escaped}%"
        rank = case(
            (func.upper(Instrument.code) == needle_upper, 0),
            (func.upper(Instrument.native_code) == needle_upper, 1),
            (Instrument.code.ilike(prefix_pattern, escape="\\"), 2),
            (Instrument.native_code.ilike(prefix_pattern, escape="\\"), 3),
            (Instrument.name.ilike(contains_pattern, escape="\\"), 4),
            else_=5,
        )
        matched = or_(
            func.upper(Instrument.code) == needle_upper,
            func.upper(Instrument.native_code) == needle_upper,
            Instrument.code.ilike(prefix_pattern, escape="\\"),
            Instrument.native_code.ilike(prefix_pattern, escape="\\"),
            Instrument.name.ilike(contains_pattern, escape="\\"),
        )
        with self.db.get_session() as session:
            rows = (
                session.execute(
                    select(Instrument)
                    .where(
                        Instrument.listing_status == status,
                        Instrument.market.in_(allowed_markets),
                        matched,
                    )
                    .order_by(rank, Instrument.code)
                    .limit(bound)
                )
                .scalars()
                .all()
            )
            for row in rows:
                session.expunge(row)
            return list(rows)

    def upsert_symbols(self, symbols: Iterable[dict[str, Any]]) -> int:
        now = utc_now()
        records = self._normalize_upsert_records(symbols, now)
        if not records:
            return 0
        with self.db.session_scope() as session:
            sqlite = session.bind.dialect.name == "sqlite"
            grouped: dict[frozenset[str], list[dict[str, Any]]] = {}
            for values, explicit_fields in records:
                grouped.setdefault(explicit_fields, []).append(values)
            for explicit_fields, values in grouped.items():
                stmt = (sqlite_insert if sqlite else pg_insert)(Instrument).values(values)
                update_values = {"updated_at": stmt.excluded.updated_at}
                for field in explicit_fields:
                    column_name = "metadata" if field == "instrument_metadata" else field
                    excluded = getattr(stmt.excluded, column_name)
                    if field == "instrument_metadata":
                        # Independent reference owners (directory, classification) share metadata.
                        excluded = (func.json_patch(Instrument.instrument_metadata, excluded) if sqlite else
                                    Instrument.instrument_metadata.op("||")(excluded))
                    if field == "source":
                        excluded = case(
                            (
                                and_(Instrument.source == "TICKFLOW", stmt.excluded.source == "FUYAO"),
                                Instrument.source,
                            ),
                            else_=stmt.excluded.source,
                        )
                    update_values[column_name] = excluded
                conflict = (
                    {"index_elements": [Instrument.code]}
                    if sqlite
                    else {"constraint": "uix_instrument_code"}
                )
                session.execute(stmt.on_conflict_do_update(**conflict, set_=update_values))
        return len(records)

    def rotation_etf_names(self, market: str, codes: Sequence[str]) -> dict[str, str]:
        """The enabled Rotation pool owns membership; coarse provider types are not a binding gate."""
        from finance_analysis.database.models.universe import Universe, UniverseMember

        if not codes or market not in {"CN", "US"}:
            return {}
        query = (
            select(Instrument.code, Instrument.name)
            .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
            .join(Universe, Universe.id == UniverseMember.universe_id)
            .where(
                Universe.key == f"{market.lower()}_index_etf",
                Universe.market == market,
                Universe.enabled.is_(True),
                Instrument.market == market,
                Instrument.listing_status == "ACTIVE",
                Instrument.code.in_(codes),
            )
        )
        with self.db.get_session() as session:
            return dict(session.execute(query).all())

    def due_business_profiles(self, market: str, now: datetime, limit: int) -> list[str]:
        from finance_analysis.database.models.portfolio import PortfolioPosition
        from finance_analysis.database.models.trend_following import TrendFollowingSnapshot as Trend
        from finance_analysis.database.models.universe import UniverseMember
        from finance_analysis.database.models.watch_list import WatchListItem

        due = Instrument.instrument_metadata["business_next_check"].as_string()
        latest = select(func.max(Trend.trade_date)).where(
            Trend.market == market, Trend.trend_period == 10,
        ).scalar_subquery()
        leaders = select(Trend.code).where(
            Trend.market == market, Trend.trend_period == 10, Trend.trade_date == latest, Trend.rank <= 50,
        )
        priority = case(
            (Instrument.code.in_(select(PortfolioPosition.symbol).where(PortfolioPosition.quantity > 0)), 0),
            (Instrument.code.in_(select(WatchListItem.code)), 1),
            (Instrument.code.in_(leaders), 2),
            (Instrument.id.in_(select(UniverseMember.instrument_id)), 3),
            else_=4,
        )
        # Some US ETFs arrive as STOCK. Match a fund label without excluding e.g. Netflix.
        etf_label = Instrument.name.regexp_match("(^|[^a-zA-Z])[Ee][Tt][Ff][Ss]?([^a-zA-Z]|$)")
        statement = select(Instrument.code).where(
            Instrument.market == market, Instrument.listing_status == "ACTIVE", Instrument.instrument_type == "STOCK",
            ~etf_label, or_(due.is_(None), due <= now.isoformat()),
        ).order_by(priority, due.asc().nulls_first(), Instrument.code).limit(limit)
        with self.db.get_session() as session:
            return list(session.scalars(statement))

    def save_business_profiles(self, results: dict[str, tuple[str, str] | None], now: datetime) -> int:
        """Lock only during merge so concurrent classification and directory updates survive."""
        saved = 0
        with self.db.session_scope() as session:
            rows = session.scalars(select(Instrument).where(
                Instrument.code.in_(results), Instrument.instrument_type == "STOCK", Instrument.listing_status == "ACTIVE",
            ).order_by(Instrument.id).with_for_update())
            for row in rows:
                metadata = dict(row.instrument_metadata or {})
                result = results[row.code]
                if result:
                    text, source = result
                    metadata["business_profile"] = {"text": text, "source": source, "observed_at": now.isoformat()}
                    saved += 1
                metadata["business_next_check"] = (now + timedelta(days=30 if result else 1)).isoformat()
                row.instrument_metadata = metadata
        return saved

    def save_us_classifications(self, classifications: dict[str, dict], observed_at: datetime) -> int:
        """Publish a complete Yahoo generation atomically without creating securities."""
        if not classifications:
            raise ValueError("Empty classification generation")
        with self.db.session_scope() as session:
            rows = session.execute(select(Instrument).where(
                Instrument.market == "US", Instrument.instrument_type == "STOCK",
                Instrument.listing_status == "ACTIVE",
            ).with_for_update()).scalars().all()
            previous = sum(bool((row.instrument_metadata or {}).get("classification")) for row in rows)
            matched = sum(row.code in classifications for row in rows)
            if not matched or matched < previous * 0.8:
                raise ValueError("US industry coverage dropped; previous generation retained")
            for row in rows:
                metadata = dict(row.instrument_metadata or {})
                metadata.pop("classification", None)
                if row.code in classifications:
                    metadata["classification"] = {
                        **classifications[row.code], "observed_at": observed_at.isoformat(),
                    }
                row.instrument_metadata = metadata
            return matched

    def mark_missing_delisted(self, market: str, active_codes: Iterable[str]) -> int:
        """Mark missing listings only after a complete primary-provider directory fetch."""
        normalized = str(market).strip().upper()
        codes = {validate_instrument_code(normalized, code) for code in active_codes}
        if not codes:
            raise ValueError("A complete instrument directory must not be empty")
        with self.db.session_scope() as session:
            result = session.execute(
                update(Instrument)
                .where(
                    Instrument.market == normalized,
                    Instrument.listing_status == "ACTIVE",
                    Instrument.code.not_in(codes),
                )
                .values(listing_status="DELISTED", updated_at=utc_now())
            )
            return int(result.rowcount or 0)

    @staticmethod
    def _normalize_upsert_records(
        symbols: Iterable[dict[str, Any]],
        now: datetime,
    ) -> list[tuple[dict[str, Any], frozenset[str]]]:
        records_by_code: dict[str, tuple[dict[str, Any], frozenset[str]]] = {}
        for item in symbols:
            market = str(item["market"]).upper()
            code = validate_instrument_code(market, item["code"])
            values = {
                "market": market,
                "code": code,
                "native_code": str(item.get("native_code") or code.rsplit(".", 1)[0]),
                "name": _normalize_security_name(item.get("name")) or code,
                "instrument_type": str(item.get("instrument_type") or "STOCK").upper(),
                "currency": str(item.get("currency") or {"CN": "CNY", "US": "USD", "HK": "HKD"}[market]),
                "listing_date": item.get("listing_date"),
                "listing_status": str(item.get("listing_status") or "ACTIVE").upper(),
                "source": str(item.get("source") or "MANUAL").upper(),
                "instrument_metadata": item.get("metadata", {}),
                "created_at": now,
                "updated_at": now,
            }
            explicit_fields = {
                field
                for field in (
                    "native_code",
                    "name",
                    "instrument_type",
                    "currency",
                    "listing_date",
                    "listing_status",
                    "source",
                )
                if field in item and item[field] is not None
            }
            if item.get("metadata"):
                explicit_fields.add("instrument_metadata")
            records_by_code[code] = (values, frozenset(explicit_fields))
        return list(records_by_code.values())


class StockRepository:
    """Provider bar queries and deterministic PostgreSQL batch UPSERTs."""

    def __init__(self, db_manager=None):
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    @staticmethod
    def _canonical_code(code: str) -> str:
        canonical = str(code or "").strip().upper()
        if canonical.endswith(".US"):
            market = "US"
        elif canonical.endswith(".HK"):
            market = "HK"
        elif canonical.endswith((".SH", ".SZ", ".BJ")):
            market = "CN"
        else:
            raise ValueError(f"Canonical ticker.region code required: {code!r}")
        return validate_instrument_code(market, canonical)

    def has_daily_data(self, instrument_id: int) -> bool:
        return self._exists(StockDaily, instrument_id)

    def _exists(self, model, instrument_id: int) -> bool:
        with self.db.get_session() as session:
            return (
                session.execute(
                    select(model.id).where(model.instrument_id == instrument_id).limit(1)
                ).scalar_one_or_none()
                is not None
            )

    def get_latest(self, code: str, days: int = 2, market: Optional[str] = None) -> list[StockDaily]:
        del market
        canonical = self._canonical_code(code)
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(StockDaily)
                    .join(Instrument)
                    .where(Instrument.code == canonical)
                    .order_by(desc(StockDaily.date))
                    .limit(days)
                )
                .scalars()
                .unique()
                .all()
            )

    def get_range(
        self,
        code: str,
        start_date: date,
        end_date: date,
        market: Optional[str] = None,
    ) -> list[StockDaily]:
        del market
        canonical = self._canonical_code(code)
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(StockDaily)
                    .join(Instrument)
                    .where(
                        Instrument.code == canonical,
                        StockDaily.date >= start_date,
                        StockDaily.date <= end_date,
                    )
                    .order_by(StockDaily.date)
                )
                .scalars()
                .unique()
                .all()
            )

    def get_daily_ranges(self, codes: Iterable[str], start_date: date, end_date: date) -> dict[str, list[Any]]:
        """Read requested histories together as scalar OHLCV rows, not ORM graphs."""
        canonical_codes = sorted({self._canonical_code(code) for code in codes})
        if not canonical_codes:
            return {}
        query = (
            select(
                Instrument.code,
                Instrument.market,
                StockDaily.date,
                StockDaily.open,
                StockDaily.high,
                StockDaily.low,
                StockDaily.close,
                StockDaily.volume,
                StockDaily.amount,
            )
            .join(Instrument)
            .where(
                Instrument.code.in_(canonical_codes),
                StockDaily.date >= start_date,
                StockDaily.date <= end_date,
            )
            .order_by(StockDaily.instrument_id, StockDaily.date)
            .execution_options(yield_per=10000)
        )
        histories: dict[str, list[Any]] = {}
        with self.db.get_session() as session:
            for row in session.execute(query).mappings():
                code = row["code"]
                histories.setdefault(code, []).append(
                    SimpleNamespace(
                        instrument=SimpleNamespace(code=code, market=row["market"]),
                        date=row["date"],
                        open=row["open"],
                        high=row["high"],
                        low=row["low"],
                        close=row["close"],
                        volume=row["volume"],
                        amount=row["amount"],
                    )
                )
        return histories

    def get_with_warmup(self, code: str, start_date: date, end_date: date, warmup_days: int) -> list[StockDaily]:
        canonical = self._canonical_code(code)
        with self.db.get_session() as session:
            warmup = list(
                session.execute(
                    select(StockDaily)
                    .join(Instrument)
                    .where(Instrument.code == canonical, StockDaily.date < start_date)
                    .order_by(StockDaily.date.desc())
                    .limit(warmup_days)
                )
                .scalars()
                .unique()
                .all()
            )
            requested = list(
                session.execute(
                    select(StockDaily)
                    .join(Instrument)
                    .where(
                        Instrument.code == canonical,
                        StockDaily.date >= start_date,
                        StockDaily.date <= end_date,
                    )
                    .order_by(StockDaily.date)
                )
                .scalars()
                .unique()
                .all()
            )
            return list(reversed(warmup)) + requested

    def daily_coverage(self, instrument_id: int, start_date: date, end_date: date) -> dict[str, Any]:
        with self.db.get_session() as session:
            bounds = session.execute(
                select(func.min(StockDaily.date), func.max(StockDaily.date)).where(
                    StockDaily.instrument_id == instrument_id
                )
            ).one()
            row = session.execute(
                select(
                    func.count(StockDaily.id),
                    func.count(StockDaily.id).filter(StockDaily.open <= 0),
                ).where(
                    StockDaily.instrument_id == instrument_id,
                    StockDaily.date >= start_date,
                    StockDaily.date <= end_date,
                )
            ).one()
            return {
                "available_date_from": bounds[0],
                "available_date_to": bounds[1],
                "available_trading_days": int(row[0] or 0),
                "missing_open_days": int(row[1] or 0),
            }

    def get_start_daily(self, *, code: str, analysis_date: date, market: Optional[str] = None) -> Optional[StockDaily]:
        del market
        canonical = self._canonical_code(code)
        with self.db.get_session() as session:
            return (
                session.execute(
                    select(StockDaily)
                    .join(Instrument)
                    .where(Instrument.code == canonical, StockDaily.date <= analysis_date)
                    .order_by(desc(StockDaily.date))
                    .limit(1)
                )
                .scalars()
                .unique()
                .one_or_none()
            )

    def get_forward_bars(
        self, *, code: str, analysis_date: date, eval_window_days: int, market: Optional[str] = None
    ) -> list[StockDaily]:
        del market
        canonical = self._canonical_code(code)
        with self.db.get_session() as session:
            return list(
                session.execute(
                    select(StockDaily)
                    .join(Instrument)
                    .where(Instrument.code == canonical, StockDaily.date > analysis_date)
                    .order_by(StockDaily.date)
                    .limit(eval_window_days)
                )
                .scalars()
                .unique()
                .all()
            )

    def latest_daily_date(self, instrument_id: int) -> Optional[date]:
        with self.db.get_session() as session:
            return session.execute(
                select(func.max(StockDaily.date)).where(StockDaily.instrument_id == instrument_id)
            ).scalar_one()

    def earliest_daily_date(self, instrument_ids: Iterable[int]) -> date | None:
        """Oldest date that a full replacement of these symbols must protect."""
        ids = sorted(set(instrument_ids))
        if not ids:
            return None
        with self.db.get_session() as session:
            return session.scalar(select(func.min(StockDaily.date)).where(StockDaily.instrument_id.in_(ids)))

    def latest_daily_dates(self, instrument_ids: Iterable[int]) -> dict[int, date]:
        """Read the latest stored date for every requested identity in one query."""
        ids = sorted(set(instrument_ids))
        if not ids:
            return {}
        with self.db.get_session() as session:
            return dict(
                session.execute(
                    select(StockDaily.instrument_id, func.max(StockDaily.date))
                    .where(StockDaily.instrument_id.in_(ids))
                    .group_by(StockDaily.instrument_id)
                ).all()
            )

    def daily_codes_on_date(self, market: str, codes: Iterable[str], trade_date: date) -> set[str]:
        selected = sorted(set(codes))
        if not selected:
            return set()
        with self.db.get_session() as session:
            return set(
                session.execute(
                    select(Instrument.code)
                    .join(StockDaily, StockDaily.instrument_id == Instrument.id)
                    .where(
                        Instrument.market == market,
                        Instrument.code.in_(selected),
                        StockDaily.date == trade_date,
                    )
                ).scalars()
            )

    def daily_ids_on_date(self, instrument_ids: Iterable[int], trade_date: date) -> set[int]:
        ids = sorted(set(instrument_ids))
        if not ids:
            return set()
        with self.db.get_session() as session:
            return set(
                session.execute(
                    select(StockDaily.instrument_id).where(
                        StockDaily.instrument_id.in_(ids),
                        StockDaily.date == trade_date,
                    )
                ).scalars()
            )

    def daily_dates(self, instrument_id: int, start_date: date, end_date: date) -> set[date]:
        with self.db.get_session() as session:
            return set(
                session.execute(
                    select(StockDaily.date).where(
                        StockDaily.instrument_id == instrument_id,
                        StockDaily.date >= start_date,
                        StockDaily.date <= end_date,
                    )
                )
                .scalars()
                .all()
            )

    def daily_closes(self, instrument_id: int, start_date: date, end_date: date) -> dict[date, float]:
        """Return stored closes for overlap checks during incremental synchronization."""
        with self.db.get_session() as session:
            rows = session.execute(
                select(StockDaily.date, StockDaily.close).where(
                    StockDaily.instrument_id == instrument_id,
                    StockDaily.date >= start_date,
                    StockDaily.date <= end_date,
                )
            ).all()
        return {trade_date: float(close) for trade_date, close in rows if close is not None}

    def upsert_daily(self, instrument_id: int, bars: Sequence[dict[str, Any]], source: str) -> UpsertStats:
        records = self._daily_records(instrument_id, bars, source)
        return self._upsert(
            StockDaily,
            records,
            "uix_stock_daily_instrument_date",
            (
                "open",
                "high",
                "low",
                "close",
                "volume",
                "amount",
                "data_source",
                "updated_at",
            ),
        )

    def replace_daily_history(
        self, instrument_id: int, bars: Sequence[dict[str, Any]], source: str, *, window_start: date = date.min
    ) -> UpsertStats:
        """Allow retention expiry, but never discard known dates inside or after the requested window."""
        records = self._daily_records(instrument_id, bars, source)
        if not records:
            raise ValueError("Refusing to replace daily history with an empty fetch result")
        with self.db.session_scope() as session:
            # Compare the exact rows affected by this transaction, including concurrent backfills.
            deleted = session.execute(
                delete(StockDaily).where(StockDaily.instrument_id == instrument_id).returning(StockDaily.date)
            ).scalars().all()
            missing = {day for day in deleted if day >= window_start}.difference(row["date"] for row in records)
            if missing:
                raise ValueError(f"full_fetch_incomplete: missing {len(missing)} stored dates, first={min(missing)}")
            session.execute(StockDaily.__table__.insert(), records)
        return UpsertStats(inserted_rows=len(records), deleted_rows=len(deleted))

    @staticmethod
    def _daily_records(instrument_id: int, bars: Sequence[dict[str, Any]], source: str) -> list[dict[str, Any]]:
        now = utc_now()
        return [
            {
                "instrument_id": instrument_id,
                "date": row["date"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
                "close": row["close"],
                "volume": row["volume"],
                "amount": row.get("amount"),
                "data_source": row.get("data_source", source),
                "created_at": now,
                "updated_at": now,
            }
            for row in bars
        ]

    def delete_daily_before(self, instrument_id: int, cutoff_date: date) -> int:
        """Delete expired daily bars for one symbol."""
        with self.db.session_scope() as session:
            result = session.execute(
                delete(StockDaily).where(
                    StockDaily.instrument_id == instrument_id,
                    StockDaily.date < cutoff_date,
                )
            )
            return int(result.rowcount or 0)

    def delete_daily_before_symbols(self, instrument_ids: Sequence[int], cutoff_date: date) -> int:
        """Delete expired daily bars for the task scope before synchronization."""
        ids = list(instrument_ids)
        if not ids:
            return 0
        with self.db.session_scope() as session:
            result = session.execute(
                delete(StockDaily).where(
                    StockDaily.instrument_id.in_(ids),
                    StockDaily.date < cutoff_date,
                )
            )
            return int(result.rowcount or 0)

    def _upsert(
        self, model, records: list[dict[str, Any]], constraint: str, update_columns: tuple[str, ...]
    ) -> UpsertStats:
        if not records:
            return UpsertStats()
        with self.db.session_scope() as session:
            stmt = pg_insert(model).values(records)
            result = session.execute(
                stmt.on_conflict_do_update(
                    constraint=constraint,
                    set_={column: getattr(stmt.excluded, column) for column in update_columns},
                ).returning(literal_column("(xmax = 0)").label("inserted"))
            )
            flags = [bool(row.inserted) for row in result]
        inserted = sum(flags)
        updated = len(flags) - inserted
        return UpsertStats(inserted, updated)


__all__ = ["InstrumentRepository", "StockRepository", "UpsertStats"]
