"""Atomic daily documents. PostgreSQL owns both evidence and concurrency control."""

from copy import deepcopy
from datetime import datetime

from sqlalchemy import func, select, tuple_, update
from finance_analysis.core.time import coerce_aware_utc, utc_now
from finance_analysis.database.models.intraday_confirmation import IntradayConfirmationSnapshot as Snapshot
from finance_analysis.database.models.intraday_confirmation import IntradayConfirmationEvaluation as Evaluation
from finance_analysis.database.models.notification import Notification, TradeAlertPreference
from finance_analysis.database.repositories.stock import InstrumentRepository
from finance_analysis.stocks.reference_data.mapping import is_meaningful_stock_name
from finance_analysis.database.models.stock import Instrument, StockDaily
from finance_analysis.trend_following.preview_cache import json_ready
from finance_analysis.intraday_confirmation.config import OBSERVATION_VERSIONS
from finance_analysis.intraday_confirmation.notification import ALERT_ROUTE, ALERT_SEVERITY, alert_scope, render_alert

ANCHOR_FIELDS = (
    "first_confirmed_at",
    "first_confirmed_price",
    "first_confirmed_quote_time",
    "first_confirmation_open",
)
CANDIDATE_FIELDS = (
    "code",
    "name",
    "candidate_source",
    "candidate_trade_date",
    "candidate_reason",
    "source_generated_at",
    "official_trend",
    "candidate_sources",
    "source_evidence",
    "instrument_type",
)


class StaleConfirmationWrite(RuntimeError):
    pass


def merge_evidence(old, incoming):
    """Frozen membership/provenance and the first anchor never change on later evaluations."""
    by_code = {r["code"]: r for r in incoming["items"]}
    result = deepcopy(old)
    result.update(status=incoming["status"], generated_at=incoming["generated_at"])
    rows = []
    for previous in old["items"]:
        current = by_code.get(previous["code"])
        if current is None:
            raise ValueError("Cannot drop a frozen candidate")
        row = {**previous, **current}
        for key in CANDIDATE_FIELDS:
            if key in previous:
                row[key] = previous[key]
            else:
                row.pop(key, None)
        if previous.get("first_confirmed_at"):
            for key in ANCHOR_FIELDS:
                row[key] = previous.get(key)
        row["return_evidence"] = previous.get("return_evidence", {})
        rows.append(row)
    if len(by_code) != len(rows):
        raise ValueError("Cannot expand a frozen candidate pool")
    result["items"] = rows
    return result


class ConfirmationStore:
    def __init__(self, db_manager=None):
        if db_manager is None:
            from finance_analysis.database.session import DatabaseManager

            db_manager = DatabaseManager.get_instance()
        self.db = db_manager

    def lock(self, market, day):
        from finance_analysis.tasks.advisory_lock import PostgreSQLAdvisoryLock

        # Stable, distinct namespace; one non-expiring lock per market and exchange day.
        namespace = {"CN": 20_261_013, "US": 20_261_014}[market]
        return PostgreSQLAdvisoryLock(day.toordinal(), db_manager=self.db, namespace=namespace)

    @staticmethod
    def serialize(row):
        return {**deepcopy(row.payload), "_revision": row.revision}

    def load(self, market, day):
        with self.db.get_session() as session:
            row = session.get(Snapshot, (market, day))
            return self.serialize(row) if row else None

    def dates(self, market):
        with self.db.get_session() as session:
            return list(
                session.scalars(
                    select(Snapshot.trade_date).where(Snapshot.market == market).order_by(Snapshot.trade_date.desc())
                )
            )

    def save(self, trading_session, payload):
        self._save(trading_session, payload)
        return self.load(trading_session.market, trading_session.day)

    def save_evaluation(self, trading_session, payload):
        """Commit the evaluation and its in-app alert, then return the alert for external delivery."""
        return self._save(trading_session, payload, notify=True)

    def _save(self, trading_session, payload, *, notify=False):
        alert = None
        market, day = trading_session.market, trading_session.day
        incoming = json_ready({k: v for k, v in payload.items() if k != "_revision"})
        if incoming.get("market") != market or incoming.get("trade_date") != day.isoformat():
            raise ValueError("Snapshot market/date mismatch")
        with self.db.session_scope() as session:
            if payload.get("_revision") is None:
                if incoming["status"] != "frozen":
                    raise ValueError("Only a frozen pool may create a daily snapshot")
                if session.bind.dialect.name == "postgresql":
                    from sqlalchemy.dialects.postgresql import insert
                else:  # Deterministic offline repository tests.
                    from sqlalchemy.dialects.sqlite import insert
                statement = (
                    insert(Snapshot)
                    .values(
                        market=market,
                        trade_date=day,
                        payload=incoming,
                        revision=1,
                        updated_at=utc_now(),
                        returns_pending=False,
                    )
                    .on_conflict_do_nothing(index_elements=["market", "trade_date"])
                )
                session.execute(statement)
            else:
                row = session.get(Snapshot, (market, day), with_for_update=True)
                if row is None or row.revision != payload["_revision"]:
                    raise StaleConfirmationWrite("Daily confirmation changed; retry from persisted evidence")
                if datetime.fromisoformat(incoming["generated_at"]) < datetime.fromisoformat(
                    row.payload["generated_at"]
                ):
                    raise StaleConfirmationWrite("Cannot publish older confirmation evidence")
                merged = merge_evidence(row.payload, incoming)
                evaluated = incoming.get("rule_version") in OBSERVATION_VERSIONS and incoming["status"] == "evaluated"
                if notify and evaluated:
                    alert = self._create_alert(session, trading_session, row.payload, merged)
                # The version predicate also guards callers whose session lock was lost.
                result = session.execute(
                    update(Snapshot)
                    .where(
                        Snapshot.market == market,
                        Snapshot.trade_date == day,
                        Snapshot.revision == row.revision,
                    )
                    .values(
                        payload=merged,
                        revision=row.revision + 1,
                        updated_at=utc_now(),
                        returns_pending=self.needs_returns(merged),
                    )
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount != 1:
                    raise StaleConfirmationWrite("Concurrent confirmation write")
                if evaluated:
                    fields = (
                        "code",
                        "state",
                        "current_status",
                        "proposed_state",
                        "conditions",
                        "data_status",
                        "confirmation_score",
                        "available_score_weight",
                        "score_breakdown",
                        "chase_risk",
                        "pending_count",
                        "reasons",
                        "metrics",
                        "trend",
                    )
                    session.add(
                        Evaluation(
                            market=market,
                            trade_date=day,
                            evaluated_at=datetime.fromisoformat(incoming["generated_at"]),
                            rule_version=incoming["rule_version"],
                            payload={"items": [{key: item.get(key) for key in fields} for item in merged["items"]]},
                        )
                    )
        return alert

    @staticmethod
    def _create_alert(session, trading_session, previous, merged):
        # Serialize with disable and exclude evidence generated before opt-in.
        preference = session.get(TradeAlertPreference, alert_scope(trading_session.market), with_for_update=True)
        evaluated_at = datetime.fromisoformat(merged["generated_at"])
        if preference is None or evaluated_at < coerce_aware_utc(preference.enabled_at):
            return None

        previous_by_code = {item["code"]: item for item in previous["items"]}
        # This map is copied from persisted evidence by merge_evidence, never from a caller's evaluation.
        recorded = merged.get("alert_notification_ids", {})
        confirmed, failed = [], []
        for item in merged["items"]:
            old = previous_by_code[item["code"]]
            flags = recorded.get(item["code"], {})
            if (
                old["state"] == "WAIT"
                and item["state"] == "CONFIRMED"
                and item.get("first_confirmed_at")
                and not old.get("first_confirmed_at")
                and "confirmed" not in flags
            ):
                confirmed.append(item)
            elif (
                old["state"] == "CONFIRMED"
                and item["state"] == "FAILED"
                and "confirmed" in flags
                and "failed" not in flags
            ):
                failed.append(item)
        if not confirmed and not failed:
            return None

        missing = [r for r in (*confirmed, *failed) if not is_meaningful_stock_name(r.get("name"), r["code"])]
        if missing:
            names = InstrumentRepository.names_in_session(session, (r["code"] for r in missing))
            confirmed = [dict(r, name=names.get(r["code"]) or r.get("name")) for r in confirmed]
            failed = [dict(r, name=names.get(r["code"]) or r.get("name")) for r in failed]
        title, content, push_content = render_alert(trading_session, merged["generated_at"], confirmed, failed)
        message = Notification(uid=None, title=title, content=content, message_type="market",
                               route_type=ALERT_ROUTE, severity=ALERT_SEVERITY)
        session.add(message)
        session.flush()
        for event, items in (("confirmed", confirmed), ("failed", failed)):
            for item in items:
                recorded.setdefault(item["code"], {})[event] = message.id
        merged["alert_notification_ids"] = recorded
        return message.id, title, push_content

    def evaluations(self, market, day, code):
        with self.db.get_session() as session:
            rows = session.scalars(
                select(Evaluation)
                .where(
                    Evaluation.market == market,
                    Evaluation.trade_date == day,
                )
                .order_by(Evaluation.evaluated_at)
            )
            return [
                dict(evaluated_at=row.evaluated_at, rule_version=row.rule_version, **item)
                for row in rows
                for item in row.payload["items"]
                if item["code"] == code
            ]

    def load_evaluation_bars(self, pairs):
        if not pairs:
            return []
        query = (
            select(
                Instrument.code,
                StockDaily.date,
                StockDaily.open,
                StockDaily.high,
                StockDaily.low,
                StockDaily.close,
                StockDaily.volume,
                StockDaily.updated_at,
                StockDaily.data_source,
            )
            .join(Instrument, Instrument.id == StockDaily.instrument_id)
            .where(tuple_(Instrument.code, StockDaily.date).in_(sorted(pairs)))
        )
        with self.db.get_session() as session:
            return [dict(row._mapping) for row in session.execute(query)]

    @staticmethod
    def needs_returns(payload):
        return any(
            row.get("first_confirmed_at")
            and row.get("first_confirmed_price") is not None
            and row.get("first_confirmation_open") is not None
            and row.get("first_confirmed_quote_time")
            and any(str(n) not in row.get("return_evidence", {}) for n in (3, 5, 10))
            for row in payload["items"]
        )

    def pending_returns(self, market, before, limit=10):
        # Old missing inputs do not starve later days: every checked snapshot moves
        # to the end, even if nothing could be realized. There is no 10-day expiry.
        with self.db.get_session() as session:
            rows = session.scalars(
                select(Snapshot)
                .where(
                    Snapshot.market == market,
                    Snapshot.trade_date < before,
                    Snapshot.returns_pending.is_(True),
                )
                .order_by(func.coalesce(Snapshot.returns_checked_at, Snapshot.updated_at), Snapshot.trade_date)
                .limit(limit)
            )
            return [self.serialize(row) for row in rows]

    def save_returns(self, market, day, evaluated, checked_at):
        incoming = {row["code"]: row for row in evaluated}
        with self.db.session_scope() as session:
            row = session.get(Snapshot, (market, day), with_for_update=True)
            if row is None:
                return
            payload = deepcopy(row.payload)
            for item in payload["items"]:
                source = incoming.get(item["code"], {})
                # Refuse to attach outcomes computed from a different anchor.
                if any(source.get(key) != item.get(key) for key in ANCHOR_FIELDS):
                    continue
                evidence = item.setdefault("return_evidence", {})
                for horizon, outcome in source.get("return_evidence", {}).items():
                    if horizon in {"3", "5", "10"}:
                        evidence.setdefault(horizon, json_ready(outcome))
            result = session.execute(
                update(Snapshot)
                .where(
                    Snapshot.market == market,
                    Snapshot.trade_date == day,
                    Snapshot.revision == row.revision,
                )
                .values(
                    payload=payload,
                    revision=row.revision + 1,
                    returns_pending=self.needs_returns(payload),
                    returns_checked_at=checked_at,
                )
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:
                raise StaleConfirmationWrite("Concurrent realized-return write")
            # Keep latest intraday evidence's generated_at/updated_at unchanged.
