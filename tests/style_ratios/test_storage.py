from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import sqlalchemy as sa
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from alembic import command
from finance_analysis.database.models.stock import Instrument
from finance_analysis.database.models.style_ratios import (
    StyleNotice,
    StylePair,
    StylePreference,
)
from finance_analysis.database.models.universe import Universe, UniverseMember
from finance_analysis.database.style_seed import seed_style
from finance_analysis.interfaces.api.v1.endpoints import style_ratios as api
from finance_analysis.style_ratios import alerts, service
from finance_analysis.style_ratios.catalog import EXTRA, PRESETS


def engine():
    return sa.create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


@pytest.mark.parametrize("fresh", [True, False])
def test_bootstrap_and_upgrade(fresh):
    db = engine()
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[2] / "alembic"))
    config.attributes["connection"] = db
    if not fresh:
        with db.begin() as c:
            for model in (Instrument, Universe, UniverseMember):
                model.__table__.create(c)
        command.stamp(config, "0122_opportunity_alert_kinds")
    command.upgrade(config, "head")
    with db.begin() as s:
        seed_style(s)
        assert set(s.scalars(sa.select(StylePair.key))) == PRESETS.keys()
        assert set(s.scalars(sa.select(Instrument.code))) >= set(EXTRA["CN"]) | set(EXTRA["US"])
        assert set(s.scalars(sa.select(Universe.key))) == {"cn_daily_sync", "us_daily_sync"}
    command.downgrade(config, "0122_opportunity_alert_kinds")
    with db.begin() as s:
        assert s.scalar(sa.select(sa.func.count()).select_from(Instrument)) >= 12
        assert not s.scalar(sa.select(sa.func.count()).select_from(UniverseMember))
    db.dispose()


@pytest.fixture
def store(monkeypatch):
    db = engine()
    for model in (StylePair, StylePreference, StyleNotice):
        model.__table__.create(db)
    sessions = sessionmaker(db)
    with sessions.begin() as s:
        for k, cfg in PRESETS.items():
            s.add(StylePair(key=k, config=cfg, market=cfg["market"]))
    manager = SimpleNamespace(get_session=sessions, session_scope=sessions.begin)
    monkeypatch.setattr(service, "get_db", lambda: manager)
    monkeypatch.setattr(alerts, "get_db", lambda: manager)
    days = [date(2025, 5, i) for i in range(6, 10)]
    state = {d: float(i + 1) for i, d in enumerate(days)}

    def batch(session, market, codes, end):
        ds = [d for d in days if d <= end]
        vs = {c: {d: p for d, p in state.items() if d <= end} for c in codes}
        legs = {
            c: dict(code=c, name="测试", source="fixture", first=str(ds[0]), last=str(max(vs[c])), gaps=0)
            for c in codes
        }
        return ds, None, vs, legs

    monkeypatch.setattr(service, "load", batch)
    monkeypatch.setattr(service, "target", lambda market, as_of=None: as_of or days[-1])
    monkeypatch.setattr(service, "maintain", lambda *args: [])
    monkeypatch.setattr(service, "UniverseResolver", lambda: None)
    monkeypatch.setattr(
        service,
        "resolve_daily_sync_scope",
        lambda m, _: [SimpleNamespace(code=c, name="测试", instrument_type="ETF") for c in EXTRA[m]],
    )
    yield manager, db, state
    db.dispose()


def test_api_isolation_read_only_and_asof(store, monkeypatch):
    manager, db, _ = store
    app = FastAPI()
    app.include_router(api.router)

    def session():
        with manager.get_session() as s:
            yield s

    app.dependency_overrides[api.get_db] = session
    client = TestClient(app)
    assert client.get("/overview").status_code == 401
    actor = SimpleNamespace(id=31)
    app.dependency_overrides[api.require_current_user] = lambda: actor
    from finance_analysis.database.repositories.user import UserRepository

    monkeypatch.setattr(UserRepository, "get_by_uid", lambda self, uid: SimpleNamespace(role="user"))
    from finance_analysis.interfaces.api import deps

    monkeypatch.setattr(deps, "get_scoped_uid", lambda request: 31)
    assert client.post("/run", json={"market": "CN"}).status_code == 403
    submitted = Mock(side_effect=lambda uid, m, key, **kw: dict(key=key, task_id="fake"))
    monkeypatch.setattr(api, "submit", submitted)
    statements = []
    sa.event.listen(db, "before_cursor_execute", lambda c, cur, sql, *_: statements.append(sql))
    items = client.get("/overview").json()["items"]
    assert len(items) == 8 and all("periods" not in item for item in items)
    assert len(statements) == 1
    base = "/pairs/cn_star_chinext_div"
    for url in ("", "/events", "/series", "/performance"):
        r = client.get(base + url, params={"as_of": "2025-05-08"})
        assert r.status_code == 200 and "2025-05-09" not in r.text
        if not url:
            detail = r.json()
            assert [leg["style_name"] for leg in detail["legs"]] == ["双创50", "中证红利"]
            assert detail["periods"][0]["end"] == "2025-05-08"
            assert detail["periods"][0]["days"] == 2
    assert all(sql.startswith("SELECT") for sql in statements) and not submitted.called
    body = dict(market="CN", a="588300.SH", b="515080.SH", name="个人", rule="fixed", lower=0.9, upper=1.1)
    assert client.patch(base, json=body).status_code == 404
    for invalid in (dict(uid=41), dict(b=body["a"]), dict(b="SPY.US"), dict(upper=0.4), dict(confirm=0)):
        assert client.post("/pairs", json=body | invalid).status_code == 422
    res = client.post("/pairs", json=body)
    assert res.status_code == 202
    key = res.json()["key"]
    path = "/pairs/" + key
    assert client.put(path + "/preferences", json=dict(favorite=True, subscribed=True)).status_code == 204
    assert client.get(path).json()["favorite"]
    actor.id = 42
    assert client.get(path).status_code == client.delete(path).status_code == 404
    assert client.put(path + "/preferences", json={"favorite": True}).status_code == 404
    actor.id = 31
    assert client.patch(path, json=body).status_code == 202
    assert not client.get(path).json()["subscribed"]
    assert client.delete(path).status_code == 204


def test_publish_replay_and_retention(store, monkeypatch):
    db, _, prices = store
    key = "cn_star_chinext_div"
    mock = Mock()
    monkeypatch.setattr(alerts, "notify", mock)

    def replay(**kwargs):
        service.publish("CN", key, **kwargs)
        with db.get_session() as s:
            return s.get(StylePair, key)

    first = replay()
    assert first.summary == replay().summary
    prices[min(prices)] = 9
    second = replay(manual=True)
    assert first.summary != second.summary
    assert not mock.called
    prices.pop(max(prices))
    stale = replay()
    assert stale.issue and stale.summary == second.summary


def test_inbox_only_dedup_and_effective_date(store, monkeypatch):
    db, _, _ = store
    key = "cn_chinext_div"
    with db.session_scope() as s:
        for uid, day in enumerate([8, 10], 1):
            s.add(StylePreference(uid=uid, key=key, rule="reverse", since=datetime(2025, 5, day, tzinfo=timezone.utc)))
    notification = Mock()
    monkeypatch.setattr(alerts, "get_notification_service", lambda: notification)
    with db.get_session() as s:
        pair = s.get(StylePair, key)
        for _ in range(2):
            alerts.notify(
                pair,
                {"reverse": [dict(day="2025-05-09", action="A", ratio=0.7, lower=0.8, upper=1.2, reason="达标")]},
                date(2025, 5, 9),
            )
    notification.persist.assert_called_once()
    assert notification.persist.call_args.kwargs["uid"] == 1
    assert "模拟转入创业板指" in notification.persist.call_args.args[0]
    notification.send.assert_not_called()


def test_pending_record_visible_to_owner(monkeypatch):
    from finance_analysis.tasks.celery import app

    lifecycle = Mock()
    monkeypatch.setattr(app, "get_task_lifecycle_service", lambda: lifecycle)
    app._create_pending_task_record(
        sender="scheduled.style_ratios_us",
        headers={"id": "private-style-task"},
        body=([], {"_trigger_source": "manual", "owner_uid": 31, "_triggered_by_uid": 31}, {}),
    )
    record = lifecycle.create_pending.call_args.kwargs["metadata"]
    assert record.uid == record.triggered_by_uid == 31
    assert record.scheduler_job_id == "style_ratios_us"


def test_etf_only_one_database_batch_and_quality(monkeypatch):
    from finance_analysis.style_ratios import data

    days = [date(2025, 5, i) for i in (7, 8, 9)]
    api = Mock()
    codes = ["QQQ.US", "SCHD.US"]
    api.get_daily_bars.return_value.data = {
        code: [SimpleNamespace(trade_date=day, close=12, volume=0 if day == days[1] else 100) for day in days]
        for code in codes
    }
    monkeypatch.setattr(data, "MarketDataService", lambda: api)
    monkeypatch.setattr(data.calendar, "get_trading_days_between", lambda *_: days)
    monkeypatch.setattr(data.calendar, "get_upcoming_trading_days", lambda *_: [date(2025, 5, 12)])
    monkeypatch.setattr(data.InstrumentRepository, "names_in_session", lambda *_: {})
    monkeypatch.setattr(data.repo, "etf_sources", lambda *_: [(c, "test", days[0], days[-1]) for c in codes])
    batch = data.load(None, "US", set(codes), days[-1])
    api.get_daily_bars.assert_called_once_with(
        codes, data.HISTORY_START, days[-1], adjustment="forward", source_policy="db_only"
    )
    assert len(api.method_calls) == 1
    assert all(l["gaps"] == 1 for l in batch[3].values())
    assert data.coverage_report(batch, codes, days[0], days[-1])[0]["missing"] == ["2025-05-08"]
