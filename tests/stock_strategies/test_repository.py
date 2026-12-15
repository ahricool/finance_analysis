from datetime import date, timedelta
from dataclasses import replace

import pytest
from sqlalchemy import select

from finance_analysis.database.models.stock_strategies import StockStrategyDay, StockStrategyRun
from finance_analysis.stock_strategies.engine import advance, initial_state
from finance_analysis.stock_strategies.registry import STRATEGIES
from .helpers import inputs

SPEC = STRATEGIES[0]
DAY = date(2026, 10, 19)


def test_atomic_daily_transition_idempotency_and_success_not_downgraded(repository):
    repository.launch(DAY, "US", lambda: {"stocks": ["A.US"]})
    repository.initialize(SPEC, "US", DAY)
    snapshot = repository.settle(SPEC, "US", DAY, None, lambda state: advance(SPEC, state, inputs(), DAY))
    assert snapshot["nav"] == 1e6
    assert repository.settle(SPEC, "US", DAY, None, lambda _: pytest.fail("replayed")) is None
    repository.attempt(SPEC, "US", DAY, "failed", "late error")
    assert repository.latest(SPEC, "US")[1]["status"] == "success"
    assert len(repository.curve(SPEC, "US")) == 1
    assert repository.history(SPEC, "US", before=DAY) == []
    with pytest.raises(ValueError, match="跨过"):
        repository.settle(SPEC, "US", DAY + timedelta(days=2), None, lambda _: None)


def test_failed_insert_rolls_back_state_and_ledger(repository):
    repository.initialize(SPEC, "US", DAY)

    def calculate(state):
        updated, snapshot = advance(SPEC, state, inputs(), DAY)
        snapshot["nav"] = -1
        return updated, snapshot

    with pytest.raises(Exception):
        repository.settle(SPEC, "US", DAY, None, calculate)
    assert repository.state(SPEC, "US")["last_date"] is None
    assert repository.state(SPEC, "US")["payload"]["sessions"] == 0
    assert repository.history(SPEC, "US") == []


def test_global_launch_anchor_survives_freeze_failure_and_stays_read_only(repository):
    def fail():
        raise ValueError("universe unavailable")

    with pytest.raises(ValueError):
        repository.launch(DAY, "US", fail)
    start, universe = repository.launch(DAY + timedelta(days=2), "US", lambda: {"stocks": ["A.US"]})
    assert start == DAY
    assert universe["stocks"] == ["A.US"]
    repository.launch(DAY, "US", lambda: pytest.fail("must retain frozen membership"))
    with repository.db.get_session() as session:
        assert list(session.scalars(select(StockStrategyDay))) == []
        assert list(session.scalars(select(StockStrategyRun))) == []


def test_trend40_version_keeps_legacy_account_and_curve_separate(repository):
    current = next(spec for spec in STRATEGIES if spec.key == "trend_quality35")
    legacy = replace(current, version="1", observation_start=date(2026, 10, 23))
    repository.initialize(legacy, "CN", DAY)
    repository.settle(legacy, "CN", DAY, None, lambda state: advance(SPEC, state, inputs(), DAY))
    repository.initialize(current, "CN", current.observation_start)
    assert current.version == "2"
    assert repository.state(current, "CN")["payload"]["sessions"] == 0
    assert repository.state(current, "CN")["payload"]["cash"] == 1e6
    assert repository.curve(current, "CN") == []
    assert repository.state(legacy, "CN")["last_date"] == DAY
    assert len(repository.curve(legacy, "CN")) == 1
    assert current.source_id("CN") != legacy.source_id("CN")


def test_opted_in_settlement_sends_committed_fills_only(repository, monkeypatch):
    from finance_analysis.database.models.notification import Notification, TradeAlertPreference
    from finance_analysis.notification import simulation as alerts

    messages = []
    monkeypatch.setattr(alerts, "push", lambda message: messages.append(message) if message else None)
    repository.initialize(SPEC, "US", DAY)
    with repository.db.session_scope() as session:
        session.add(TradeAlertPreference(scope=f"stock:US:{SPEC.key}", uid=1))

    def calculate(state):
        state, snapshot = advance(SPEC, state, inputs(), DAY)
        snapshot["payload"]["fills"] = [dict(action="SELL", name="样本", code="A.US", quantity=2, price=3,
                                            amount=6, signal_date=DAY.isoformat(), pnl=1, reasons=["止盈"])]
        return state, snapshot

    repository.settle(SPEC, "US", DAY, None, calculate)
    assert repository.settle(SPEC, "US", DAY, None, calculate) is None
    with repository.db.get_session() as session:
        message = session.scalars(select(Notification)).one()
        assert message.uid is None and messages[0][0] == message.id
        assert all(text in message.content for text in ("平仓 A.US - 样本", "累计总收益", "空仓", "止盈", "USD"))


def test_recent_fills_window_and_limit_are_per_account(repository):
    other = STRATEGIES[2]
    _, template = advance(SPEC, initial_state(), inputs(), DAY)
    with repository.db.session_scope() as session:
        for spec, active in ((SPEC, (8, 12, 19, 20)), (other, (19, 20))):
            for age in range(21):
                fills = [dict(code=f"{i}.US", action="BUY") for i in range(4)] if age in active else []
                session.add(StockStrategyDay(
                    strategy_key=spec.key, version=spec.version, market="US", trade_date=DAY - timedelta(days=age),
                    **dict(template, payload=dict(fills=fills)),
                ))
    result = repository.recent_fills([SPEC, other], "US")
    assert [(DAY - f["trade_date"]).days for f in result[SPEC.key]] == [8] * 4 + [12] * 4 + [19] * 2
    assert [f["code"] for f in result[SPEC.key][-2:]] == ["0.US", "1.US"]
    assert [(DAY - f["trade_date"]).days for f in result[other.key]] == [19] * 4
