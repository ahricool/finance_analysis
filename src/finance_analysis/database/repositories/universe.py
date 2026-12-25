"""Persistence and recursive resolution for unified universes."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select, update

from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.models.universe import Universe, UniverseInclude, UniverseMember


class UniverseCycleError(ValueError):
    pass


@dataclass(frozen=True)
class MembershipSyncStats:
    inserted: int = 0
    deleted: int = 0
    total: int = 0


class UniverseRepository:
    def __init__(self, db_manager=None):
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    def get_by_key(self, key: str) -> Universe | None:
        with self.db.get_session() as session:
            row = session.execute(select(Universe).where(Universe.key == key)).scalar_one_or_none()
            if row is not None:
                session.expunge(row)
            return row

    def list_index_memberships(self, code: str) -> list[dict[str, str]]:
        """Read current enabled index memberships in one join, without resolving strategy universes."""
        with self.db.get_session() as session:
            rows = session.execute(
                select(Universe.key, Universe.name, UniverseMember.source)
                .select_from(Instrument)
                .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
                .join(Universe, Universe.id == UniverseMember.universe_id)
                .where(
                    Instrument.code == code.strip().upper(),
                    Universe.universe_type == "INDEX",
                    Universe.enabled.is_(True),
                )
                .order_by(Universe.key)
            ).mappings().all()
            return [dict(row) for row in rows]

    def list_members(self, universe_id: int) -> list[UniverseMember]:
        with self.db.get_session() as session:
            rows = list(session.execute(
                select(UniverseMember).where(UniverseMember.universe_id == universe_id)
            ).scalars().unique())
            for row in rows:
                session.expunge(row)
            return rows

    def list_included_universes(self, universe_id: int) -> list[Universe]:
        with self.db.get_session() as session:
            rows = list(session.execute(
                select(Universe).join(UniverseInclude, Universe.id == UniverseInclude.included_universe_id)
                .where(UniverseInclude.universe_id == universe_id, Universe.enabled.is_(True))
            ).scalars())
            for row in rows:
                session.expunge(row)
            return rows

    def list_market_instruments(self, market: str) -> list[Instrument]:
        with self.db.get_session() as session:
            rows = list(session.execute(
                select(Instrument).where(
                    Instrument.market == market,
                    Instrument.instrument_type == "STOCK",
                    Instrument.listing_status == "ACTIVE",
                ).order_by(Instrument.code)
            ).scalars())
            for row in rows:
                session.expunge(row)
            return rows

    def replace_members(self, key: str, instruments: Iterable[dict[str, Any]], source: str) -> int:
        return self.replace_members_with_stats(key, instruments, source).total

    def replace_members_with_stats(
        self, key: str, instruments: Iterable[dict[str, Any]], source: str
    ) -> MembershipSyncStats:
        # Deduplicate within this index only; other index memberships are independent.
        records = list({str(item["code"]).strip().upper(): item for item in instruments}.values())
        with self.db.session_scope() as session:
            universe = session.execute(select(Universe).where(Universe.key == key)).scalar_one()
            codes = {str(item["code"]).strip().upper() for item in records}
            ids = dict(session.execute(select(Instrument.code, Instrument.id).where(Instrument.code.in_(codes))).all())
            missing = sorted(codes - set(ids))
            if missing:
                raise ValueError(f"Universe instruments are not registered: {', '.join(missing[:10])}")
            existing = dict(
                session.execute(
                    select(Instrument.code, UniverseMember.id)
                    .join(UniverseMember, UniverseMember.instrument_id == Instrument.id)
                    .where(UniverseMember.universe_id == universe.id)
                ).all()
            )
            stale_codes = set(existing) - codes
            if stale_codes:
                session.execute(
                    delete(UniverseMember).where(
                        UniverseMember.id.in_([existing[code] for code in stale_codes])
                    )
                )
            inserted = 0
            for item in records:
                code = str(item["code"]).strip().upper()
                if code in existing:
                    session.execute(
                        update(UniverseMember)
                        .where(UniverseMember.id == existing[code])
                        .values(source=source, member_metadata=item.get("metadata", {}))
                    )
                    continue
                session.add(
                    UniverseMember(
                        universe_id=universe.id,
                        instrument_id=ids[code],
                        source=source,
                        member_metadata=item.get("metadata", {}),
                    )
                )
                inserted += 1
        return MembershipSyncStats(inserted=inserted, deleted=len(stale_codes), total=len(codes))


@dataclass
class UniverseComposition:
    """Optional attribution from the same traversal that supplies the daily sync instruments."""

    members: dict[str, set[str]] = field(default_factory=dict)
    index_codes: set[str] = field(default_factory=set)
    observed_at: datetime | None = None


class UniverseResolver:
    def __init__(self, repository: UniverseRepository | None = None):
        self.repository = repository or UniverseRepository()

    def resolve_universe(
        self, key: str, *, composition: UniverseComposition | None = None,
    ) -> tuple[Instrument, ...]:
        resolved = self._resolve(key, path=(), composition=composition)
        return tuple(resolved[code] for code in sorted(resolved))

    def _resolve(
        self, key: str, path: tuple[str, ...], composition: UniverseComposition | None,
    ) -> dict[str, Instrument]:
        if key in path:
            raise UniverseCycleError(f"Universe include cycle: {' -> '.join((*path, key))}")
        universe = self.repository.get_by_key(key)
        if universe is None or not universe.enabled:
            raise ValueError(f"Enabled universe not found: {key}")
        if universe.universe_type == "MARKET":
            members = self.repository.list_market_instruments(universe.market)
        else:
            rows = self.repository.list_members(universe.id)
            members = [member.instrument for member in rows]
            if composition is not None and universe.universe_type == "INDEX":
                composition.index_codes.update(item.code for item in members)
                for row in rows:
                    if row.updated_at and (not composition.observed_at or row.updated_at > composition.observed_at):
                        composition.observed_at = row.updated_at
        resolved = {item.code: item for item in members}
        for child in self.repository.list_included_universes(universe.id):
            resolved.update(self._resolve(child.key, (*path, key), composition))
        if composition is not None:
            composition.members[key] = set(resolved)
        return resolved


def resolve_daily_sync_scope(
    market: str, resolver: UniverseResolver, *, composition: UniverseComposition | None = None,
) -> list[Instrument]:
    """Resolve the explicit system-owned daily synchronization universe."""
    key = f"{market.lower()}_daily_sync"
    if composition is None:
        rows = resolver.resolve_universe(key)
    else:
        rows = resolver.resolve_universe(key, composition=composition)
    return [
        instrument for instrument in rows
        if instrument.market == market and instrument.listing_status == "ACTIVE"
    ]


__all__ = [
    "MembershipSyncStats", "UniverseComposition", "UniverseCycleError",
    "UniverseRepository", "UniverseResolver", "resolve_daily_sync_scope",
]
