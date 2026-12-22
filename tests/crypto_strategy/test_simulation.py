import math
from decimal import Decimal

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.contracts.metrics import HOUR
from finance_analysis.crypto_strategy import simulation as sim
from finance_analysis.database.models.contracts import FuturesContract, FuturesMetricSample
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

D = Decimal


def _prod_session_factory(engine):
    """Match production `DatabaseManager._SessionLocal` (`autoflush=False`, `expire_on_commit=False`)."""
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def _init_sim_schema(engine, symbols=("BTCUSDT", "ETHUSDT", "NVDAUSDT", "SOXLUSDT", "XAUUSDT", "CLUSDT", "SOLUSDT", "XRPUSDT", "XAGUSDT")):
    for model in (FuturesContract, FuturesMetricSample, SimulationAccount, SimulationTrade):
        model.__table__.create(engine)
    with Session(engine) as session, session.begin():
        for sym in symbols:
            session.add(FuturesContract(symbol=sym, category="COIN"))


def _make_trending_snapshot(symbol: str, end: int, side: int = 1, base: float = 100.0, slope: float = 0.00005):
    bars = []
    n_min = 1440
    start = end - n_min * sim.MINUTE
    px = base
    for idx in range(n_min):
        # Realistic trend with mild pullbacks on recent tail so meso_ext stays healthy (<2.4 ATR)
        step = slope * (0.35 if idx >= n_min - 90 and idx % 3 == 0 else (1.0 if idx % 7 != 5 else -0.4))
        nxt = px * (1.0 + side * step)
        bars.append({
            "timestamp": start + idx * sim.MINUTE,
            "open": round(px, 6),
            "high": round(max(px, nxt) * 1.0022, 6),
            "low": round(min(px, nxt) * 0.9978, 6),
            "close": round(nxt, 6),
            "volume": 10.0,
            "turnover": round(10.0 * nxt, 4),
            "closed": True,
        })
        px = nxt
    daily = []
    for d in range(12, 0, -1):
        dp0 = base * (1.0 - side * 0.018 * (d + 1))
        dp1 = base * (1.0 - side * 0.018 * d)
        daily.append({
            "timestamp": end - (d + 1) * 24 * 60 * sim.MINUTE,
            "open": round(dp0, 6),
            "high": round(max(dp0, dp1) * 1.012, 6),
            "low": round(min(dp0, dp1) * 0.988, 6),
            "close": round(dp1, 6),
            "volume": 1000.0,
            "turnover": round(1000.0 * dp1, 2),
        })
    last_px = bars[-1]["close"]
    return {
        "symbol": symbol,
        "quote": {"price": last_px, "timestamp": end + 20_000, "funding_rate": 0.0001 * side},
        "bars": bars,
        "daily": daily,
        "buy_share": 0.56 if side > 0 else 0.44,
        "funding_rate": 0.0001 * side,
        "spread_bps": 2.0,
    }


def test_migration_matches_registered_metadata(monkeypatch):
    module = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0105_crypto_simulation").module
    with create_engine("sqlite://").begin() as connection:
        monkeypatch.setattr(module, "op", Operations(MigrationContext.configure(connection)))
        module.upgrade()
        state_module = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0107_simulation_signal_state").module
        monkeypatch.setattr(state_module, "op", module.op)
        connection.exec_driver_sql("INSERT INTO crypto_simulation_account (strategy, started, evaluated, realized, status)"
                                   " VALUES ('fa_corr_swing_12h_1x', 1, 2, 25, 'RUNNING')")
        state_module.upgrade()
        assert connection.exec_driver_sql("SELECT realized, signal_state FROM crypto_simulation_account").one() == (25, None)
        from datetime import datetime, timezone
        from finance_analysis.database.models.crypto_strategy import ContractExecution, ContractRiskState
        from finance_analysis.database.models.live_trade import LiveTradeControl
        from sqlalchemy import MetaData, Table
        LiveTradeControl.__table__.create(connection)
        m0097 = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0097_paper_trade").module
        monkeypatch.setattr(m0097, "op", module.op)
        m0097.upgrade()
        reflected = MetaData()
        legacy_strategy = Table("paper_strategy", reflected, autoload_with=connection)
        legacy_intent = Table("paper_intent", reflected, autoload_with=connection)
        execution = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0108_contract_execution").module
        monkeypatch.setattr(execution, "op", module.op)
        now_ts = datetime.now(timezone.utc)
        connection.execute(LiveTradeControl.__table__.insert().values(id=1, enabled=True))
        connection.execute(legacy_strategy.insert().values(
            symbol="ETHUSDT", config={}, enabled=True, cursor=0, status="WAITING", updated_at=now_ts,
        ))
        for action in ("SIGNAL", "CLOSE"):
            connection.execute(legacy_intent.insert().values(
                id=action, symbol="ETHUSDT", action=action, payload={}, status="QUEUED",
                created_at=now_ts, updated_at=now_ts,
            ))
        execution.upgrade()
        assert not connection.execute(select(LiveTradeControl.enabled)).scalar_one()
        assert connection.execute(select(legacy_strategy.c.status)).scalar_one() == "LEGACY_EXIT_ONLY"
        assert dict(connection.execute(select(legacy_intent.c.action, legacy_intent.c.status)).all()) == {
            "SIGNAL": "BLOCKED", "CLOSE": "QUEUED",
        }
        from sqlalchemy.schema import CreateTable
        from finance_analysis.database.models.live_trade import LiveAccountSnapshot, LiveExchangeRecord
        from finance_analysis.database.models.crypto_simulation import SimulationFunding
        for model in (LiveAccountSnapshot, LiveExchangeRecord):
            connection.execute(CreateTable(model.__table__))
        performance = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0118_strategy_performance").module
        monkeypatch.setattr(performance, "op", module.op)
        performance.upgrade()
        for table in (SimulationAccount.__table__, SimulationTrade.__table__, ContractExecution.__table__,
                      SimulationFunding.__table__):
            assert set(table.columns.keys()) == {c["name"] for c in inspect(connection).get_columns(table.name)}
        performance.downgrade()
        for model in (LiveAccountSnapshot, LiveExchangeRecord):
            model.__table__.drop(connection)
        # 0113 drops legacy paper_strategy/paper_intent and creates contract_risk_state
        m0113 = ScriptDirectory.from_config(Config("alembic.ini")).get_revision("0113_contract_risk_state").module
        monkeypatch.setattr(m0113, "op", module.op)
        m0113.upgrade()
        assert not inspect(connection).has_table("paper_strategy")
        assert not inspect(connection).has_table("paper_intent")
        assert set(ContractRiskState.__table__.columns.keys()) == {
            c["name"] for c in inspect(connection).get_columns("contract_risk_state")
        }
        with pytest.raises(RuntimeError, match="irreversible"):
            m0113.downgrade()
        connection.exec_driver_sql("DROP TABLE IF EXISTS contract_risk_state")
        execution.downgrade()
        connection.exec_driver_sql("DROP TABLE IF EXISTS paper_exchange_record")
        connection.exec_driver_sql("DROP TABLE IF EXISTS paper_account_snapshot")
        LiveTradeControl.__table__.drop(connection)
        state_module.downgrade()
        module.downgrade()
        assert inspect(connection).get_table_names() == []


def test_confirmed_minute_inputs():
    now = 400 * sim.MINUTE + 20_000
    end = 400 * sim.MINUTE
    bars = [{"closed": True, "timestamp": t, "close": 100 if t < end - sim.MINUTE else 101}
            for t in range(0, end, sim.MINUTE)]
    rows = sim.confirmed([*bars, {"closed": True, "timestamp": end},
                          {"closed": False, "timestamp": end - sim.MINUTE}], now)
    assert rows == bars


def test_swing_portfolio_ratchet_and_slot_cap():
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end = 20_000 * 720 * sim.MINUTE
    now = end + 20_000
    snapshots = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end, side=1, base=100.0, slope=0.00007),
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", end, side=1, base=200.0, slope=0.00005),
        "NVDAUSDT": _make_trending_snapshot("NVDAUSDT", end, side=-1, base=150.0, slope=0.00006),
        "SOXLUSDT": _make_trending_snapshot("SOXLUSDT", end, side=1, base=50.0, slope=0.00008),
    }

    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, snapshots, now)

    with ProdSession() as session:
        swing_trades = list(session.scalars(
            select(SimulationTrade).where(SimulationTrade.strategy == sim.CORR_SWING, SimulationTrade.closed.is_(None))
        ))
        assert 1 <= len(swing_trades) <= 4
        gross = sum(abs(t.quantity) * t.entry for t in swing_trades)
        assert gross <= D("1000.01")
        btc_pos = next(t for t in swing_trades if t.symbol == "BTCUSDT")
        entry_px = float(btc_pos.entry)

    # Advance post-fill closed 1m bar (`t_peak = end + 60_000`, finalized at `t_peak + 60_000`), then retrace
    peak_px = round(entry_px * (1 + float(btc_pos.profile["tier2_trigger"]) + 0.01), 4)
    t_peak = end + 60_000
    t_after_close = t_peak + 65_000
    snapshots_peak = {
        sym: {
            **snap,
            "quote": {"price": peak_px if sym == "BTCUSDT" else snap["quote"]["price"], "timestamp": t_after_close},
            "bars": [*snap["bars"], {
                "timestamp": t_peak,
                "open": entry_px,
                "high": peak_px,
                "low": entry_px,
                "close": peak_px,
                "volume": 10.0,
                "turnover": 10.0 * peak_px,
                "closed": True,
            }] if sym == "BTCUSDT" else snap["bars"],
        }
        for sym, snap in snapshots.items()
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, snapshots_peak, t_after_close)
        btc_pos = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == sim.CORR_SWING, SimulationTrade.symbol == "BTCUSDT",
            SimulationTrade.closed.is_(None),
        ))
        assert btc_pos.stage == 2

    retrace_px = round(entry_px * 1.04, 4)
    snapshots_retrace = {
        sym: {
            **snap,
            "bars": [],
            "quote": {
                "price": retrace_px if sym == "BTCUSDT" else snap["quote"]["price"],
                "timestamp": t_after_close + 5000,
            },
        }
        for sym, snap in snapshots.items()
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, snapshots_retrace, t_after_close + 5000)
        btc_pos = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == sim.CORR_SWING, SimulationTrade.symbol == "BTCUSDT",
            SimulationTrade.reason == "RATCHET_TRAIL",
        ))
        assert btc_pos.closed == t_after_close + 5000
        assert btc_pos.reason == "RATCHET_TRAIL"
        assert btc_pos.profit > 0

    # At next 12h boundary, verify slot cap <= top_k even if one surviving position has a stale quote
    next_end = end + 720 * sim.MINUTE
    next_now = next_end + 25_000
    stale_nvda_snaps = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", next_end, side=1, base=110.0, slope=0.00007),
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", next_end, side=1, base=210.0, slope=0.00005),
        "XAUUSDT": _make_trending_snapshot("XAUUSDT", next_end, side=1, base=2600.0, slope=0.00006),
        "CLUSDT": _make_trending_snapshot("CLUSDT", next_end, side=1, base=70.0, slope=0.00006),
        "NVDAUSDT": {**snapshots["NVDAUSDT"], "quote": {"price": 140.0, "timestamp": next_now - 60_000}},
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, stale_nvda_snaps, next_now)
        open_after = list(session.scalars(
            select(SimulationTrade).where(SimulationTrade.strategy == sim.CORR_SWING, SimulationTrade.closed.is_(None))
        ))
        assert len(open_after) <= 4


def test_overview_uses_latest_mark_and_keeps_idle_presets(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from finance_analysis.interfaces.api.v1.endpoints.crypto_strategy import simulation_router

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)

    @contextmanager
    def get_session():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(sim.DatabaseManager, "get_instance", lambda: SimpleNamespace(get_session=get_session))
    with Session(engine) as session, session.begin():
        session.add(SimulationAccount(strategy=sim.TRADFI, started=1, evaluated=2, realized=10,
                                      price=200, quote_time=2, status="RUNNING"))
        session.add(SimulationTrade(
            strategy=sim.TRADFI, symbol="BTCUSDT", opened=1, quantity=D("2"),
            entry=D("100"), stage=1, profile={"mark_price": "105", "mark_time": 2},
        ))
        session.add(SimulationTrade(
            strategy=sim.TRADFI, symbol="XAUUSDT", opened=1, quantity=D("-1"),
            entry=D("50"), stage=0, profile={"mark_price": "47", "mark_time": 2},
        ))
        # Add 22 closed trades to prove open positions older than limit(20) still count in equity
        for idx in range(22):
            session.add(SimulationTrade(
                strategy=sim.TRADFI, symbol="SOLUSDT", opened=10 + idx, closed=20 + idx,
                quantity=D("1"), entry=D("10"), exit=D("10"), profit=D("0"), reason="TREND_EXIT", stage=0,
            ))

    app = FastAPI()
    app.include_router(simulation_router, prefix="/crypto/simulation")
    response = TestClient(app).get("/crypto/simulation")
    assert response.status_code == 200
    by_key = {item["strategy"]: item for item in response.json()["items"]}
    assert set(by_key) == set(sim.ACTIVE_CATALOG)

    idle = by_key["perp_gk_exp_ccgk_early_8h_1x"]
    assert idle["status"] == "WAITING" and idle["equity"] is None and idle["trades"] == []
    active = by_key[sim.TRADFI]
    assert active["status"] == "STALE"
    # BTC unrealized = +10, XAU short unrealized = +3 -> total unrealized = +13, realized = +10 -> equity = 1023
    assert (active["unrealized"], active["equity"]) == (13, 1023)
    assert len(active["open_positions"]) == 2


def test_autoflush_false_same_tick_and_restart_window_stop_cooldown():
    """Review #2: under production autoflush=False, same-tick and post-restart same-window stops never reopen."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end0 = 21_000 * 720 * sim.MINUTE
    snaps0 = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end0, side=1, base=100.0, slope=0.00007),
        "XRPUSDT": _make_trending_snapshot("XRPUSDT", end0, side=1, base=200.0, slope=0.00006),
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, snaps0, end0 + 20_000)

    # Window 1 (`end1`): BTC crashes on live quote at `end1 + 20_000` (same tick as rebalance!) while bars < end1 stayed bullish
    end1 = end0 + 720 * sim.MINUTE
    btc_bull = _make_trending_snapshot("BTCUSDT", end1, side=1, base=100.0, slope=0.00007)
    eth_bull = _make_trending_snapshot("XRPUSDT", end1, side=1, base=200.0, slope=0.00006)
    snaps1 = {
        "BTCUSDT": {**btc_bull, "quote": {"price": 85.0, "timestamp": end1 + 20_000, "funding_rate": 0.0001}},
        "XRPUSDT": eth_bull,
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, snaps1, end1 + 20_000)

    with ProdSession() as session:
        btc_rows = list(session.scalars(select(SimulationTrade).where(
            SimulationTrade.strategy == sim.CORR_SWING, SimulationTrade.symbol == "BTCUSDT",
        )))
        assert len(btc_rows) == 1 and btc_rows[0].closed == end1 + 20_000
        assert btc_rows[0].reason in {"STOP_LOSS", "INITIAL_STOP"}

    # Window 2 (`end2`): ETH stops at `end2 + 5_000` (before 15s rebalance window), session commits/restarts,
    # then at `end2 + 25_000` ETH has bullish bars & recovered quote -> must remain cooled down for `end2`.
    end2 = end1 + 720 * sim.MINUTE
    with ProdSession() as session, session.begin():
        eth_open = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == sim.CORR_SWING,
            SimulationTrade.symbol == "XRPUSDT",
            SimulationTrade.closed.is_(None),
        ))
        crash_px = float(eth_open.entry) * 0.85
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "XRPUSDT": {"symbol": "XRPUSDT", "quote": {"price": crash_px, "timestamp": end2 + 5_000}, "bars": [], "daily": []},
        }, end2 + 5_000)

    snaps2_rebalance = {
        "XRPUSDT": _make_trending_snapshot("XRPUSDT", end2, side=1, base=200.0, slope=0.00007),
        "XAUUSDT": _make_trending_snapshot("XAUUSDT", end2, side=1, base=2500.0, slope=0.00007),
    }
    snaps2_rebalance["XRPUSDT"]["quote"]["timestamp"] = end2 + 25_000
    snaps2_rebalance["XAUUSDT"]["quote"]["timestamp"] = end2 + 25_000
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, snaps2_rebalance, end2 + 25_000)

    with ProdSession() as session:
        open_syms = set(session.scalars(select(SimulationTrade.symbol).where(
            SimulationTrade.strategy == sim.CORR_SWING, SimulationTrade.closed.is_(None),
        )))
        assert "XRPUSDT" not in open_syms
        assert "XAUUSDT" in open_syms


def test_max_loss_persists_across_waiting_quote_and_liquidates_remaining_legs():
    """Review #4: WAITING_QUOTE must never overwrite MAX_LOSS while unclosed legs await fresh quotes."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    t0 = 10_000_000
    with ProdSession() as session, session.begin():
        session.add(SimulationAccount(
            strategy=sim.CORR_SWING, started=t0, evaluated=t0, realized=D("0"), status="RUNNING",
        ))
        # Combined loss (-20 on BTC + -1040 on NVDA = -1060) breaches max_loss=1000 even though BTC alone only realizes -20
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="BTCUSDT", opened=t0,
            quantity=D("2"), entry=D("100"), stage=0,
            profile={"mark_price": "100", "mark_time": t0},
        ))
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="NVDAUSDT", opened=t0,
            quantity=D("52"), entry=D("100"), stage=0,
            profile={"mark_price": "80", "mark_time": t0},
        ))

    # Tick 1: BTC drops to 90 (realizes -20), NVDA has no fresh quote (floating -1040 from last mark -> total -1060 <= -1000)
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 90, "timestamp": t0 + 5_000}, "bars": [], "daily": []},
        }, t0 + 5_000)

    with ProdSession() as session:
        acct = session.get(SimulationAccount, sim.CORR_SWING)
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        assert acct.status == "MAX_LOSS" and acct.realized == D("-20")
        assert nvda.closed is None and nvda.profile.get("pending_exit_reason") == "MAX_LOSS"

    # Tick 2: complete quote outage -> must NOT overwrite MAX_LOSS with WAITING_QUOTE
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {}, t0 + 10_000)

    with ProdSession() as session:
        assert session.get(SimulationAccount, sim.CORR_SWING).status == "MAX_LOSS"

    # Tick 3 (after restart): NVDA quote recovers and bounces to 105 (+260 profit, so net +240 > -1000),
    # yet durable MAX_LOSS liquidation intent MUST still close NVDA and keep account halted.
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 105, "timestamp": t0 + 15_000}, "bars": [], "daily": []},
        }, t0 + 15_000)

    with ProdSession() as session:
        acct = session.get(SimulationAccount, sim.CORR_SWING)
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        assert acct.status == "MAX_LOSS"
        assert nvda.closed == t0 + 15_000 and nvda.reason == "MAX_LOSS" and nvda.profit == D("260")
        assert acct.realized == D("240")


def test_portfolio_weight_rebalance_trim_add_and_unscoreable_incumbent_preserved(monkeypatch):
    """Review #5 & #6: resize same-direction incumbents (40%->5% trim & 10%->40% add) and never TREND_EXIT unscoreable legs."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end1 = 22_000 * 720 * sim.MINUTE
    now1 = end1 + 20_000
    btc_snap = _make_trending_snapshot("BTCUSDT", end1, side=1, base=100.0, slope=0.00007)
    btc_snap["quote"] = {"price": 110.0, "timestamp": now1, "funding_rate": 0.0001}
    xau_snap = _make_trending_snapshot("XAUUSDT", end1, side=1, base=2000.0, slope=0.00007)
    xau_snap["quote"] = {"price": 2000.0, "timestamp": now1, "funding_rate": 0.0001}
    # XRPUSDT is held and has a fresh quote, but its minute bars are missing (`bars=[]`) -> unscoreable!
    eth_unscoreable = {
        "symbol": "XRPUSDT",
        "quote": {"price": 210.0, "timestamp": now1, "funding_rate": 0.0001},
        "bars": [],
        "daily": [],
    }
    # XAGUSDT is held, has complete bars, and will receive target weight 0.0 -> genuine TREND_EXIT
    sol_snap = _make_trending_snapshot("XAGUSDT", end1, side=1, base=50.0, slope=0.00005)
    sol_snap["quote"] = {"price": 52.0, "timestamp": now1, "funding_rate": 0.0}

    with ProdSession() as session, session.begin():
        session.add(SimulationAccount(
            strategy=sim.CORR_SWING, started=end1 - 100_000, evaluated=end1 - 50_000,
            realized=D("0"), status="RUNNING",
        ))
        # BTC held at 40% ($400 entry -> 4 units @ 100, now worth $440 at px=110)
        btc_prof = sim.fa_core.exit_profile(0.03, sim.config(sim.CORR_SWING), D("100"),
                                            entry_time=end1 - 100_000, signed_quantity=D("4"))
        session.add(
            SimulationTrade(
                strategy=sim.CORR_SWING,
                symbol="BTCUSDT",
                opened=end1 - 100_000,
                quantity=D("4"),
                entry=D("100"),
                stage=1,
                profile={
                    **btc_prof,
                    "tp1_done": True,
                    "peak_price": "112",
                    "stop_price": "101.05",
                    "mark_price": "100",
                    "mark_time": end1 - 50_000,
                },
            )
        )
        # ETH held at $100 (0.5 units @ 200, now worth $105 at px=210), missing bars -> must NOT be closed!
        eth_prof = sim.fa_core.exit_profile(0.03, sim.config(sim.CORR_SWING), D("200"),
                                            entry_time=end1 - 100_000, signed_quantity=D("0.5"))
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="XRPUSDT", opened=end1 - 100_000,
            quantity=D("0.5"), entry=D("200"), stage=0,
            profile={**eth_prof, "mark_price": "200", "mark_time": end1 - 50_000},
        ))
        # SOL held at $100 (2 units @ 50, now worth $104 at px=52), scoreable & omitted from targets -> TREND_EXIT
        sol_prof = sim.fa_core.exit_profile(0.03, sim.config(sim.CORR_SWING), D("50"),
                                            entry_time=end1 - 100_000, signed_quantity=D("2"))
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="XAGUSDT", opened=end1 - 100_000,
            quantity=D("2"), entry=D("50"), stage=0,
            profile={**sol_prof, "mark_price": "50", "mark_time": end1 - 50_000},
        ))

    # Pre-rebalance equity at current quotes: 1000 + 4*(110-100) + 0.5*(210-200) + 2*(52-50) = 1000 + 40 + 5 + 4 = 1049
    base_cfg = sim.config(sim.CORR_SWING)
    monkeypatch.setattr(
        sim,
        "config",
        lambda key: {**base_cfg, "open_close_only": False, "max_slot_weight": 0.45} if key == sim.CORR_SWING else base_cfg,
    )
    monkeypatch.setattr(sim.fa_core, "select_portfolio", lambda *_, **__: {"BTCUSDT": 0.05, "XAUUSDT": 0.35})
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": btc_snap,
            "XRPUSDT": eth_unscoreable,
            "XAGUSDT": sol_snap,
            "XAUUSDT": xau_snap,
        }, now1)

    with ProdSession() as session:
        acct = session.get(SimulationAccount, sim.CORR_SWING)
        eth_row = session.scalar(select(SimulationTrade).where(
            SimulationTrade.symbol == "XRPUSDT", SimulationTrade.closed.is_(None),
        ))
        sol_row = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "XAGUSDT"))
        btc_open = session.scalar(select(SimulationTrade).where(
            SimulationTrade.symbol == "BTCUSDT", SimulationTrade.closed.is_(None),
        ))
        btc_trim = session.scalar(select(SimulationTrade).where(
            SimulationTrade.symbol == "BTCUSDT", SimulationTrade.reason == "REBALANCE_TRIM",
        ))
        # Review #6: ETH (missing bars) was NOT closed as TREND_EXIT; SOL (scored & dropped) WAS closed as TREND_EXIT
        assert eth_row is not None and eth_row.quantity == D("0.5")
        assert sol_row.closed == now1 and sol_row.reason == "TREND_EXIT" and sol_row.profit == D("4")
        # Review #5 (TRIM 40% -> 5%): BTC open notional is now 5% * 1049 = 52.45 (shrunk ~8x from $440!)
        expected_btc_qty = (D("0.05") * D("1049")) / D("110")
        assert abs(btc_open.quantity - expected_btc_qty) < D("1e-8")
        assert btc_open.entry == D("100") and btc_open.stage >= 1
        assert D(btc_open.profile["stop_price"]) >= D("101.05")
        assert btc_trim is not None and abs((btc_trim.quantity + btc_open.quantity) - D("4")) < D("1e-8")
        # Exact equity conservation: 1000 + realized + unrealized == 1049
        open_all = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))))
        unreal = sum(t.quantity * (D(t.profile["mark_price"]) - t.entry) for t in open_all)
        assert abs((sim.INITIAL_EQUITY + acct.realized + unreal) - D("1049")) < D("1e-6")

    # Next 12h boundary: a protected leg must reject the requested increase from 5% to 40%.
    end2 = end1 + 720 * sim.MINUTE
    now2 = end2 + 20_000
    btc_snap2 = _make_trending_snapshot("BTCUSDT", end2, side=1, base=105.0, slope=0.00007)
    btc_snap2["quote"] = {"price": 115.0, "timestamp": now2, "funding_rate": 0.0001}
    monkeypatch.setattr(sim.fa_core, "select_portfolio", lambda *_, **__: {"BTCUSDT": 0.40, "XAUUSDT": 0.35})
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": btc_snap2,
            "XRPUSDT": {**eth_unscoreable, "quote": {"price": 210.0, "timestamp": now2}},
            "XAUUSDT": {**xau_snap, "bars": _make_trending_snapshot("XAUUSDT", end2, side=1, base=2000.0)["bars"],
                        "quote": {"price": 2000.0, "timestamp": now2}},
        }, now2)

    with ProdSession() as session:
        acct2 = session.get(SimulationAccount, sim.CORR_SWING)
        btc_scaled = session.scalar(select(SimulationTrade).where(
            SimulationTrade.symbol == "BTCUSDT", SimulationTrade.closed.is_(None),
        ))
        assert abs(btc_scaled.quantity - expected_btc_qty) < D("1e-8")
        assert btc_scaled.entry == D("100")
        assert D(btc_scaled.profile["stop_price"]) >= D("101.05")
        open_all2 = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))))
        gross2 = sum(abs(t.quantity) * D(t.profile["mark_price"]) for t in open_all2)
        unreal2 = sum(t.quantity * (D(t.profile["mark_price"]) - t.entry) for t in open_all2)
        eq2 = sim.INITIAL_EQUITY + acct2.realized + unreal2
        assert gross2 <= eq2 + D("0.01")


def test_sim_prefill_peak_ignored_climax_monotonic_long_short_and_regressed_quote_rejected():
    """Review #8, #9 & #11: ignore pre-fill bars, advance intermediate peaks, persist climax stop for LONG/SHORT, reject regressed quotes."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end = 23_000 * 720 * sim.MINUTE
    opened = end + 20_000
    cfg = sim.config(sim.CORR_SWING)

    with ProdSession() as session, session.begin():
        session.add(SimulationAccount(
            strategy=sim.CORR_SWING, started=opened, evaluated=opened, realized=D("0"), status="RUNNING",
        ))
        # Simulate legacy peak_bar="0" row to prove pre-fill candle (`end - MINUTE` @ 125.0) cannot false-trigger
        long_prof = {
            **sim.fa_core.exit_profile(0.03, cfg, D("100")),
            "peak_bar": "0",
            "mark_price": "100",
            "mark_time": opened,
        }
        short_prof = sim.fa_core.exit_profile(0.03, cfg, D("200"), entry_time=opened, signed_quantity=D("-2"))
        short_prof.update({"mark_price": "200", "mark_time": opened})
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="BTCUSDT", opened=opened,
            quantity=D("2"), entry=D("100"), stage=0, profile=long_prof,
        ))
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="NVDAUSDT", opened=opened,
            quantity=D("-2"), entry=D("200"), stage=0, profile=short_prof,
        ))

    # Tick 1 (`opened + 5s`): pre-fill bar `end - MINUTE` closed at 125 (+25%!) while current quote is 101 -> MUST stay stage 0 & open!
    prefill_bar = {
        "timestamp": end - sim.MINUTE, "open": 100.0, "high": 126.0, "low": 100.0,
        "close": 125.0, "volume": 10.0, "turnover": 1250.0, "closed": True,
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 101.0, "timestamp": opened + 5_000}, "bars": [prefill_bar], "daily": []},
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 199.0, "timestamp": opened + 5_000}, "bars": [], "daily": []},
        }, opened + 5_000)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        assert btc.closed is None and btc.stage == 0 and D(btc.profile["peak_price"]) == D("101")

    # Review #11: Regressed quote (`opened + 2_000 < opened + 5_000`) at crash price 70.0 (within 15s of `opened + 10_000`)
    # MUST be rejected by ALL execution paths (neither STOP_LOSS nor MAX_LOSS may trigger!)
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 70.0, "timestamp": opened + 2_000}, "bars": [], "daily": []},
        }, opened + 10_000)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        acct = session.get(SimulationAccount, sim.CORR_SWING)
        assert btc.closed is None and acct.status == "WAITING_QUOTE"

    # Review #8 (multi-bar missed peak) & Review #9 (climax tightening persisted across restart for BOTH LONG & SHORT):
    # Feed 2 post-fill bars where the FIRST bar (`end`) hit extreme Tier-2 peak (`120` for BTC long, `160` for NVDA short)
    # and the SECOND bar (`end + MINUTE`) already pulled back (`116` / `166`), PLUS 24*15m climax history (`meso_ext >= 3.2`).
    climax_long_bars = []
    climax_short_bars = []
    base_start = end + 3 * sim.MINUTE - 360 * sim.MINUTE
    for i in range(358):
        ts = base_start + i * sim.MINUTE
        climax_long_bars.append({
            "timestamp": ts, "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0,
            "volume": 5.0, "turnover": 500.0, "closed": True,
        })
        climax_short_bars.append({
            "timestamp": ts, "open": 200.0, "high": 200.4, "low": 199.6, "close": 200.0,
            "volume": 5.0, "turnover": 1000.0, "closed": True,
        })
    climax_long_bars.extend([
        {"timestamp": end + sim.MINUTE, "open": 100.0, "high": 120.5, "low": 100.0, "close": 120.0, "volume": 20.0, "turnover": 2400.0, "closed": True},
        {"timestamp": end + 2 * sim.MINUTE, "open": 120.0, "high": 120.0, "low": 115.5, "close": 116.0, "volume": 20.0, "turnover": 2320.0, "closed": True},
    ])
    climax_short_bars.extend([
        {"timestamp": end + sim.MINUTE, "open": 200.0, "high": 200.0, "low": 159.5, "close": 160.0, "volume": 20.0, "turnover": 3200.0, "closed": True},
        {"timestamp": end + 2 * sim.MINUTE, "open": 160.0, "high": 166.5, "low": 160.0, "close": 166.0, "volume": 20.0, "turnover": 3320.0, "closed": True},
    ])
    t_eval = end + 3 * sim.MINUTE + 5_000
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 116.5, "timestamp": t_eval}, "bars": climax_long_bars, "daily": []},
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 164.5, "timestamp": t_eval}, "bars": climax_short_bars, "daily": []},
        }, t_eval)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        # Intermediate peaks (120.5 & 159.5) were captured despite not being the final bar!
        assert btc.stage == 2 and D(btc.profile["peak_price"]) == D("120.5")
        assert nvda.stage == 2 and D(nvda.profile["peak_price"]) == D("159.5")
        # Climax tightens the 2.8R trail to 70% of its normal distance.
        btc_climax_stop = D(btc.profile["stop_price"])
        nvda_climax_stop = D(nvda.profile["stop_price"])
        assert btc_climax_stop > D("112.8")
        assert nvda_climax_stop == D("171.26")

    # Restart with marks that only breach the persisted, tighter climax stops.
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 112.5, "timestamp": t_eval + 5_000}, "bars": [], "daily": []},
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 172.0, "timestamp": t_eval + 5_000}, "bars": [], "daily": []},
        }, t_eval + 5_000)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        assert btc.closed == t_eval + 5_000 and btc.reason == "RATCHET_TRAIL"
        assert nvda.closed == t_eval + 5_000 and nvda.reason == "RATCHET_TRAIL"


def test_delete_contract_blocks_open_simulation_position_409_and_prevents_race():
    """Deleting a contract with open simulation trade returns 409; once closed, deletion succeeds."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from finance_analysis.database.models.opportunity_alert import OpportunityAlertPreference
    from finance_analysis.interfaces.api.deps import get_db, require_admin
    from finance_analysis.interfaces.api.v1.endpoints import crypto

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (FuturesContract, SimulationAccount, SimulationTrade, FuturesMetricSample, OpportunityAlertPreference):
        model.__table__.create(engine)
    ProdSession = _prod_session_factory(engine)

    with ProdSession() as session, session.begin():
        session.add(FuturesContract(symbol="NVDAUSDT", category="EQUITY", underlying_symbol="NVDA.US"))
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN", underlying_symbol="BTC.CRYPTO"))
        session.add(SimulationAccount(
            strategy=sim.CORR_SWING, started=1, evaluated=2, realized=D("0"), status="RUNNING",
        ))
        session.add(SimulationTrade(
            strategy=sim.CORR_SWING, symbol="NVDAUSDT", opened=1, quantity=D("2"), entry=D("120"), stage=0,
        ))

    app = FastAPI()
    app.include_router(crypto.router, prefix="/api/v1/crypto")

    def override_db():
        with ProdSession() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[require_admin] = lambda: object()

    with TestClient(app) as client:
        # While NVDAUSDT has an open SimulationTrade, deletion MUST fail with 409 Conflict
        blocked = client.delete("/api/v1/crypto/contracts/NVDAUSDT")
        assert blocked.status_code == 409

        with ProdSession() as session, session.begin():
            assert session.get(FuturesContract, "NVDAUSDT") is not None
            tr = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
            tr.closed, tr.exit, tr.profit, tr.reason = 10, D("125"), D("10"), "TREND_EXIT"

        # Once closed, deletion succeeds cleanly with 204
        deleted = client.delete("/api/v1/crypto/contracts/NVDAUSDT")
        assert deleted.status_code == 204

    # Even if an in-flight snapshot batch still contained deleted NVDAUSDT, advance_portfolio checks FuturesContract and skips it
    end = 24_000 * 720 * sim.MINUTE
    now = end + 20_000
    stale_universe_snaps = {
        "NVDAUSDT": _make_trending_snapshot("NVDAUSDT", end, side=1, base=130.0, slope=0.00008),
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end, side=1, base=100.0, slope=0.00006),
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, stale_universe_snaps, now)

    with ProdSession() as session:
        open_syms = set(session.scalars(select(SimulationTrade.symbol).where(SimulationTrade.closed.is_(None))))
        assert "NVDAUSDT" not in open_syms
        assert "BTCUSDT" in open_syms
    engine.dispose()


def _channel_snapshot(end, side, price, *, minute=True):
    from finance_analysis.contracts.metrics import DAY

    day = end // DAY * DAY
    daily = []
    for n in range(30):
        base = 100 + side * (n - 29)
        daily.append(dict(timestamp=day - (30 - n) * DAY, open=base, high=base + 2, low=base - 2,
                          close=base, turnover=100, volume=1))
    bar = dict(timestamp=end - sim.MINUTE, open=price, high=price, low=price, close=price,
               volume=1, turnover=price, closed=True)
    return {"daily": daily, "quote": {"price": price, "timestamp": end + 1000}, "bars": [bar] if minute else []}


def test_turtle_long_and_short_pyramids_restart_stop_and_reentry():
    from finance_analysis.contracts.metrics import DAY

    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    sessions = _prod_session_factory(engine)
    start = 365 * DAY + sim.MINUTE
    for index in range(4):
        end = start + index * sim.MINUTE
        snaps = {sym: _channel_snapshot(end, side, 100 + 2 * side * (index + 1))
                 for sym, side in [("BTCUSDT", 1), ("ETHUSDT", -1), ("SOXLUSDT", 1)]}
        with sessions.begin() as session:
            sim.advance_portfolio(session, sim.TURTLE, snaps, end + 1000)
        with sessions.begin() as session:
            sim.advance_portfolio(session, sim.TURTLE, snaps, end + 2000)
            trades = list(session.scalars(select(SimulationTrade).order_by(SimulationTrade.symbol)))
            assert [t.symbol for t in trades] == ["BTCUSDT", "ETHUSDT"]
            assert [t.profile["units"] for t in trades] == [min(index + 1, 2)] * 2, (index, [t.profile for t in trades])
            assert trades[0].quantity > 0 > trades[1].quantity
            assert all(abs(t.quantity) * D(t.profile["mark_price"]) <= 500 for t in trades)
    with sessions.begin() as session:
        for trade in session.scalars(select(SimulationTrade)):
            side = 1 if trade.quantity > 0 else -1
            assert D(trade.profile["stop_price"]) == D(100-4*side)
    # Cross each existing stop with no daily or minute data. A new breakout can enter on a later bar.
    end += sim.MINUTE
    with sessions.begin() as session:
        sim.advance_portfolio(session, sim.TURTLE, {
            sym: {"quote": {"price": price, "timestamp": end}} for sym, price in [("BTCUSDT", 95), ("ETHUSDT", 105)]
        }, end)
    for index, price in enumerate((102, 98, 102)):
        end += sim.MINUTE
        snap = _channel_snapshot(end, 1, price)
        with sessions.begin() as session:
            sim.advance_portfolio(session, sim.TURTLE, {"BTCUSDT": snap}, end + 1000)
            closed = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_not(None))))
            assert len(closed) == 2 and all(t.reason == "CHANNEL_STOP" for t in closed)
            assert abs(session.get(SimulationAccount, sim.TURTLE).realized - sum(t.profit for t in closed)) < D("1e-8")
            positions = list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))))
            assert len(positions) == 1


def test_turtle_ignores_incomplete_days_minutes_and_pre_signal_quotes():
    from finance_analysis.contracts.metrics import DAY

    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    end = 365 * DAY + sim.MINUTE
    snap = _channel_snapshot(end, 1, 101)
    levels = sim.turtle.daily_levels(snap["daily"], end - sim.MINUTE)
    assert levels.upper == 102 and levels.atr == 4
    current = dict(snap["daily"][-1], timestamp=end - sim.MINUTE, high=999999)
    assert sim.turtle.daily_levels([*snap["daily"], current], end - sim.MINUTE) == levels
    assert sim.turtle.daily_levels(snap["daily"][:-1], end - sim.MINUTE) is None
    cases = [
        lambda s, e: {**s, "quote": {"timestamp": e - 500, "price": 101}},
        lambda s, e: {**s, "bars": [dict(s["bars"][0], closed=False)]},
        lambda s, e: {**s, "bars": [dict(s["bars"][0], turnover=0)]},
    ]
    for update in cases:
        with Session(engine) as session, session.begin():
            bad = update(_channel_snapshot(end, 1, 101), end)
            sim.advance_portfolio(session, sim.TURTLE, {"BTCUSDT": bad}, end + 1000)
            assert not list(session.scalars(select(SimulationTrade)))
        end += sim.MINUTE


def test_swing_risk_uses_signed_aligned_hourly_returns_and_causal_cutoff():
    from finance_analysis.contracts.metrics import HOUR
    from finance_analysis.crypto_strategy import swing_risk

    end = HOUR * 500
    cfg = sim.config(sim.CORR_SWING)
    closes = {h * HOUR: 100 * (1.005 if h % 2 else 1.0) for h in range(500)}
    history = {"A": closes.copy(), "B": closes.copy()}
    def target(side, source, dd=0):
        chosen = [("A", 1, 1.0, {"r_unit": 0.08}), ("B", side, 1.0, {"r_unit": 0.08})]
        return swing_risk.gross_target(chosen, [0.5, 0.5], source, end, dd, 2, 2, cfg)

    prior = target(1, {})
    assert target(1, history) < prior < target(-1, history)
    assert target(1, {"A": closes}) == prior
    assert target(-1, history, 0.20) < target(-1, history)
    before = target(1, history)
    history["A"][end + HOUR] = 5000
    assert target(1, history) == before


def test_swing_rebalance_retains_same_side_quantity_and_uses_shared_catalog():
    from finance_analysis.crypto_strategy.catalog import CATALOG
    from finance_analysis.database.repositories.contracts import hourly_closes

    assert sim.CORR_SWING in CATALOG and sim.TURTLE in CATALOG
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    period = 720 * sim.MINUTE
    end = 40_000 * period
    snap = _make_trending_snapshot("BTCUSDT", end)
    with Session(engine) as session, session.begin():
        for stamp in (end, end + 5 * sim.MINUTE, end + 60 * sim.MINUTE):
            session.add(FuturesMetricSample(symbol="BTCUSDT", timestamp=stamp, period="5m", price={"close": 100}))
        session.flush()
        assert hourly_closes(session, ["BTCUSDT"], end - period, end + 5 * sim.MINUTE) == {"BTCUSDT": {end: 100}}
        sim.advance_portfolio(session, sim.CORR_SWING, {"BTCUSDT": snap}, end + 20_000)
        trade = session.scalars(select(SimulationTrade)).one()
        qty = trade.quantity
        assert 0 < qty * trade.entry <= 420
    with Session(engine) as session, session.begin():
        end += period
        snap = _make_trending_snapshot("BTCUSDT", end, base=101)
        sim.advance_portfolio(session, sim.CORR_SWING, {"BTCUSDT": snap}, end + 20_000)
        trade = session.scalars(select(SimulationTrade)).one()
        assert trade.closed is None and abs(trade.quantity - qty) < D("1e-8")
        acct = session.get(SimulationAccount, sim.CORR_SWING)
        assert acct.decision == end and D(acct.signal_state["peak_equity"]) > sim.INITIAL_EQUITY


def test_swing_keeps_low_weight_winner_and_blocks_recent_stop_across_restart():
    cfg = sim.config(sim.CORR_SWING)
    data = {s: {"entry_score": 0.6, "hold_score": 0.6, "allow_entry": True, "r_unit": r,
                "cluster": i, "pair_group": 0, "wrapper_mult": 1.0}
            for i, (s, r) in enumerate([("BTCUSDT", .012), ("SPYUSDT", .012), ("XAUUSDT", .012), ("CLUSDT", .12)])}
    # The selection is independent of the minimum size for opening new legs.
    weights = sim.fa_core.select_portfolio(data, {"CLUSDT": 1}, {**cfg, "target_port_vol": 0.02}, drawdown=.25)
    assert 0 < weights["CLUSDT"] < .02

    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    end = 40_000 * 720 * sim.MINUTE
    with Session(engine) as session, session.begin():
        session.add(SimulationAccount(strategy=sim.CORR_SWING, started=1, evaluated=end - sim.MINUTE,
                                      realized=0, status="RUNNING"))
        session.add(SimulationTrade(strategy=sim.CORR_SWING, symbol="BTCUSDT", opened=1, entry=100, quantity=1,
                                    closed=end - 300 * sim.MINUTE, exit=98, reason="INITIAL_STOP", profit=-2, stage=0))
    with Session(engine) as session, session.begin():
        sim.advance_portfolio(session, sim.CORR_SWING, {"BTCUSDT": _make_trending_snapshot("BTCUSDT", end)},
                              end + 20_000)
        assert not list(session.scalars(select(SimulationTrade).where(SimulationTrade.closed.is_(None))))


@pytest.mark.asyncio
async def test_daily_cache_retries_one_failed_contract_without_losing_other_snapshots(monkeypatch):
    from finance_analysis.contracts.metrics import DAY, HOUR
    attempts = []

    def fetch(symbol, limit):
        attempts.append(symbol)
        if symbol == "ETHUSDT" and attempts.count(symbol) == 1:
            raise RuntimeError("history unavailable")
        return [{"timestamp": DAY}]

    monkeypatch.setattr(sim, "_DAILY_CACHE", {})
    monkeypatch.setattr(sim.contracts, "daily", fetch)
    now = 40 * DAY + 12 * HOUR
    symbols = ["BTCUSDT", "ETHUSDT"]
    rows = await sim._daily_bars_cached(symbols, now)
    assert rows == {"BTCUSDT": [{"timestamp": DAY}], "ETHUSDT": []}
    assert await sim._daily_bars_cached(symbols, now + 5000) == rows
    rows = await sim._daily_bars_cached(symbols, now + sim.MINUTE)
    assert rows["ETHUSDT"] == rows["BTCUSDT"]
    assert attempts.count("BTCUSDT") == 1 and attempts.count("ETHUSDT") == 2


TRADFI_END = 160 * HOUR


@pytest.fixture
def tradfi_session():
    engine = create_engine("sqlite://")
    _init_sim_schema(engine, ("QQQUSDT", "SOXLUSDT", "SPYUSDT", "XAUUSDT"))
    with _prod_session_factory(engine).begin() as session:
        yield session
    engine.dispose()


def _candle(ts, price=100, turnover=100):
    return dict(timestamp=ts, open=price, high=price, low=price, close=price, turnover=turnover, volume=1)


def _tradfi_snapshot(now, *, traded=True, side=1, price=100):
    end = now // (4 * HOUR) * (4 * HOUR)
    logs = [.0001 * side * i for i in range(-159, 1)]
    logs[-5:-2] = [-side * .0055] * 3
    return {
        "quote": {"timestamp": now, "price": str(price)},
        "hourly": [_candle(end + i * HOUR, price * math.exp(log)) for i, log in enumerate(logs, -160)],
        "hourly_synced_at": end,
        "current_bar": _candle(now // sim.MINUTE * sim.MINUTE, price, 100 if traded else 0),
    }


def _tradfi_tick(session, now, snapshots):
    sim.advance_portfolio(session, sim.TRADFI, snapshots, now)
    sim.publish_allocation(session, sim.TRADFI, now)
    return session.get(SimulationAccount, sim.TRADFI)


def _assert_pending(account):
    assert account.status == "RUNNING" and account.decision is None
    assert not account.allocation["targets"] and not (account.signal_state or {}).get("last_decision")


def test_tradfi_recovery_publishes_only_active_declared_contract_and_protects_exit(tradfi_session):
    now = TRADFI_END + 20_000
    snapshots = {s: _tradfi_snapshot(now, traded=s != "SPYUSDT") for s in ("QQQUSDT", "SPYUSDT", "SOXLUSDT")}
    _assert_pending(_tradfi_tick(tradfi_session, now, snapshots))

    now = TRADFI_END + sim.MINUTE
    for snap in snapshots.values():
        snap["bars"] = [dict(snap["current_bar"], closed=True)]
        snap["current_bar"] = _candle(now, turnover=0)
        snap["quote"]["timestamp"] = now
    account = _tradfi_tick(tradfi_session, now, snapshots)
    assert account.decision == TRADFI_END
    assert set(account.allocation["targets"]) == {"QQQUSDT"}
    target = account.allocation["targets"]["QQQUSDT"]
    assert target["qty_revision"] == now and target["flexible_eligible"]
    assert 1 <= target["leverage"] <= 20 and 0 < D(target["weight"]) <= D(".50")
    snapshots["QQQUSDT"]["quote"] = {"timestamp": now + 5000, "price": str(D(target["stop_price"]) * D(".99"))}
    _tradfi_tick(tradfi_session, now + 5000, snapshots)
    assert account.allocation["targets"] == {}
    trade = tradfi_session.scalar(select(SimulationTrade))
    assert trade.closed == now + 5000 and trade.profit < 0 and trade.reason == "INITIAL_STOP"


@pytest.mark.parametrize("lag", ["sync", "last_hour", "empty", "first_trade"])
def test_tradfi_waits_for_complete_pool_before_committing(tradfi_session, lag):
    now = TRADFI_END + (20_000 if lag == "first_trade" else 15_000)
    spy = _tradfi_snapshot(now, traded=lag != "first_trade")
    if lag == "sync":
        spy["hourly_synced_at"] -= HOUR
    elif lag == "last_hour":
        spy["hourly"].pop()
    elif lag == "empty":
        spy["hourly"] = []
    _assert_pending(_tradfi_tick(tradfi_session, now, {"QQQUSDT": _tradfi_snapshot(now), "SPYUSDT": spy}))
    now = TRADFI_END + (35_000 if lag == "first_trade" else 25_000)
    snapshots = {sym: _tradfi_snapshot(now) for sym in ("QQQUSDT", "SPYUSDT")}
    account = _tradfi_tick(tradfi_session, now, snapshots)
    assert account.decision == TRADFI_END and set(account.allocation["targets"]) == set(snapshots)
    assert {row["symbol"] for row in account.signal_state["last_decision"]["top"]} == set(snapshots)


def test_tradfi_outage_excludes_stale_hourly_at_grace_deadline(tradfi_session):
    assert sim.TRADFI_READY_GRACE_MS == 120_000 < sim.PORTFOLIO_WINDOW_MS
    for offset in (15_000, 115_000, 120_000):
        now = TRADFI_END + offset
        snapshots = {sym: _tradfi_snapshot(now) for sym in ("QQQUSDT", "SPYUSDT")}
        # Rows alone would generate a valid signal, but the refresh never succeeded.
        snapshots["SPYUSDT"]["hourly_synced_at"] -= HOUR
        account = _tradfi_tick(tradfi_session, now, snapshots)
        if offset < 120_000:
            _assert_pending(account)
    assert account.decision == TRADFI_END and set(account.allocation["targets"]) == {"QQQUSDT"}
    assert [row["symbol"] for row in account.signal_state["last_decision"]["top"]] == ["QQQUSDT"]


def test_tradfi_retains_closed_boundary_trade_during_quiet_next_minute(tradfi_session):
    now = TRADFI_END + 65_000
    snap = _tradfi_snapshot(now, traded=False)
    snap["bars"] = [dict(_candle(TRADFI_END), closed=True)]
    account = _tradfi_tick(tradfi_session, now, {"SPYUSDT": snap})
    assert account.decision == TRADFI_END and set(account.allocation["targets"]) == {"SPYUSDT"}


def test_tradfi_activity_uses_only_valid_trades_in_elapsed_boundary_minutes():
    end = TRADFI_END
    now = end + 2 * sim.MINUTE + 5000
    snap = {"current_bar": _candle(end + 2 * sim.MINUTE, turnover=0)}
    closed = [(end - sim.MINUTE, 100, 100, 100, 100, 1, 100),
              (end, 100, 100, 100, 100, 1, 0),
              (end + sim.MINUTE, 0, 100, 0, 100, 1, 100),
              (end + 3 * sim.MINUTE, 100, 100, 100, 100, 1, 100)]
    assert not sim._tradfi_actively_trading_at_boundary(snap, closed, end, now)
    closed[2] = (end + sim.MINUTE, 100, 100, 100, 100, 1, 100)
    assert sim._tradfi_actively_trading_at_boundary(snap, closed, end, now)


def test_tradfi_closed_or_ineligible_candidates_do_not_delay_selection(tradfi_session):
    now = TRADFI_END + 20_000
    weekend = _tradfi_snapshot(now, traded=False)
    weekend["hourly"][-1]["turnover"] = 0
    weekend["hourly_synced_at"] -= HOUR
    tradfi_session.info["eligible_symbols"] = {"QQQUSDT", "SPYUSDT", "SOXLUSDT"}
    snapshots = {"QQQUSDT": _tradfi_snapshot(now), "SPYUSDT": weekend, "SOXLUSDT": {}, "XAUUSDT": {}}
    account = _tradfi_tick(tradfi_session, now, snapshots)
    assert account.decision == TRADFI_END and set(account.allocation["targets"]) == {"QQQUSDT"}


def _open_tradfi(session, monkeypatch, side, risk):
    # Use real entry selection and sizing, controlling only the exact risk unit.
    now = TRADFI_END + 20_000
    snap = _tradfi_snapshot(now, side=side)
    signal = sim.tradfi_trend_recovery.features("QQQUSDT", snap["hourly"], TRADFI_END)
    with monkeypatch.context() as patch:
        patch.setattr(sim.tradfi_trend_recovery, "features", lambda *args: dict(signal, r_unit=risk))
        account = _tradfi_tick(session, now, {"QQQUSDT": snap})
    trade = session.scalar(select(SimulationTrade))
    assert trade.quantity * side > 0 and trade.stage == 0
    assert D(trade.profile["r_unit"]) == D(str(risk))
    assert sim.fa_core.valid_profile(trade.profile, risk_bounds=sim.config(sim.TRADFI)["risk_bounds"])
    return account, trade


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("risk", [.007, .0085, .0099, .01, .13])
def test_tradfi_initial_protection_on_next_mark(tradfi_session, monkeypatch, side, risk):
    account, trade = _open_tradfi(tradfi_session, monkeypatch, side, risk)
    stop = 100 * (1 - side * min(D(".06"), 2 * D(str(risk))))
    assert D(trade.profile["stop_price"]) == stop
    now = trade.opened + 5000
    quote = {"price": str(stop - side * D(".01")), "timestamp": now}
    _tradfi_tick(tradfi_session, now, {"QQQUSDT": {"quote": quote}})
    assert trade.reason == "INITIAL_STOP" and trade.closed == now and trade.profit < 0
    assert account.allocation["targets"] == {}


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("exit_stage,reason", [(1, "RATCHET_LOCK"), (2, "RATCHET_TRAIL")])
def test_tradfi_closed_peaks_tighten_only_stops(tradfi_session, monkeypatch, side, exit_stage, reason):
    account, trade = _open_tradfi(tradfi_session, monkeypatch, side, .0075)
    revision = account.allocation["revision"]
    target = dict(account.allocation["targets"]["QQQUSDT"])
    previous = D(target["stop_price"])
    monkeypatch.setattr(sim.fa_core, "trailing_meso_extension", lambda *_: 9.)
    trade.profile = {**trade.profile, "meso_ext": "9"}
    stages = [(1, "2.5"), (2, "3.8"), (2, "4.5")] if exit_stage == 2 else [(1, "2.5")]
    for i, (stage, multiple) in enumerate(stages):
        ts = TRADFI_END + i * sim.MINUTE
        now = ts + sim.MINUTE + 5000
        peak = 100 + side * D(".75") * D(multiple)
        bar = dict(_candle(ts, str(peak)), closed=True)
        snap = {"bars": [bar], "quote": {"price": str(peak), "timestamp": now}}
        _tradfi_tick(tradfi_session, now, {"QQQUSDT": snap})
        assert trade.stage == stage and D(trade.profile["peak_price"]) == peak
        assert "meso_ext" not in trade.profile
        stop = 100 + side * D(".75") * D(".35") if stage == 1 else peak - side * D(".75") * D("1.8")
        assert D(trade.profile["stop_price"]) == stop and side * (stop - previous) > 0
        assert account.allocation["revision"] == revision
        assert account.allocation["targets"]["QQQUSDT"] == {**target, "stop_price": trade.profile["stop_price"]}
        previous = stop

    quote = {"timestamp": now + 5000, "price": str(stop - side * D(".01"))}
    _tradfi_tick(tradfi_session, now + 5000, {"QQQUSDT": {"quote": quote}})
    assert trade.reason == reason and trade.closed == now + 5000 and trade.profit > 0
    assert account.allocation["targets"] == {}


@pytest.mark.parametrize("reason", ["INITIAL_STOP", "RATCHET_LOCK", "RATCHET_TRAIL"])
def test_tradfi_waiting_tick_protects_then_blocks_reentry_for_240_minutes(tradfi_session, monkeypatch, reason):
    assert sim.config(sim.TRADFI)["cooldown_minutes"] == 240
    account, trade = _open_tradfi(tradfi_session, monkeypatch, 1, 0.0075)
    end = TRADFI_END + 4 * HOUR
    now = end + 15_000
    high, mark = {"INITIAL_STOP": (100, 98), "RATCHET_LOCK": (102, 100), "RATCHET_TRAIL": (103, 101)}[reason]
    snap = _tradfi_snapshot(now, price=mark)
    snap["bars"] = [dict(_candle(end - sim.MINUTE, high), closed=True)]
    _tradfi_tick(tradfi_session, now, {"QQQUSDT": snap, "SPYUSDT": {}})
    assert trade.reason == reason and account.decision == TRADFI_END and not account.allocation["targets"]
    for window in range(3):
        now = end + window * 4 * HOUR + 25_000
        account = _tradfi_tick(tradfi_session, now, {"QQQUSDT": _tradfi_snapshot(now)})
        assert account.decision == end + window * 4 * HOUR
        assert bool(account.allocation["targets"]) == (window == 2)


@pytest.mark.parametrize("hold,reason", [(-0.10, None), (-0.101, "TREND_EXIT"), (None, "OPPOSITE_SIGNAL")])
def test_tradfi_incumbent_threshold_and_reversal(tradfi_session, monkeypatch, hold, reason):
    account, trade = _open_tradfi(tradfi_session, monkeypatch, 1, 0.0075)
    now = TRADFI_END + 4 * HOUR + 20_000
    snap = _tradfi_snapshot(now, side=-1)
    if hold is not None:
        signal = sim.tradfi_trend_recovery.features("QQQUSDT", snap["hourly"], now - 20_000)
        signal.update(hold_score=hold, allow_entry=False, entry_score=0.0)
        monkeypatch.setattr(sim.tradfi_trend_recovery, "features", lambda *args: signal)
    _tradfi_tick(tradfi_session, now, {"QQQUSDT": snap})
    assert account.decision == now - 20_000 and trade.reason == reason
    assert (trade.closed == now) == (reason is not None)
    targets = account.allocation["targets"]
    if reason == "TREND_EXIT":
        assert not targets
    else:
        assert (D(targets["QQQUSDT"]["weight"]) < 0) == (reason == "OPPOSITE_SIGNAL")


def test_tradfi_second_seat_preserves_first_quantity_leverage_and_lock(tradfi_session, monkeypatch):
    account, trade = _open_tradfi(tradfi_session, monkeypatch, 1, 0.02)
    original = account.allocation["targets"]["QQQUSDT"]
    quantity = trade.quantity
    now = TRADFI_END + sim.MINUTE + 5000
    snap = {"quote": {"price": "106", "timestamp": now}, "bars": [dict(_candle(TRADFI_END, 106), closed=True)]}
    _tradfi_tick(tradfi_session, now, {"QQQUSDT": snap})
    lock = trade.profile["stop_price"]
    assert trade.stage == 1 and D(lock) > 100
    now = TRADFI_END + 4 * HOUR + 20_000
    _tradfi_tick(tradfi_session, now, {"QQQUSDT": _tradfi_snapshot(now, price=106), "SPYUSDT": _tradfi_snapshot(now)})
    targets = account.allocation["targets"]
    assert set(targets) == {"QQQUSDT", "SPYUSDT"}
    assert trade.quantity == quantity and trade.stage == 1 and trade.profile["stop_price"] == lock
    assert targets["QQQUSDT"]["qty_revision"] == original["qty_revision"]
    assert targets["QQQUSDT"]["leverage"] == original["leverage"] < targets["SPYUSDT"]["leverage"]


def test_m02_holding_reprices_on_12h_boundary_and_only_resizes_at_deadband(monkeypatch):
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    sessions = _prod_session_factory(engine)
    symbol = "BTCUSDT"
    end = 22_000 * 720 * sim.MINUTE
    opened = end - sim.MINUTE
    choices = iter([(3, 0.14), (3, 0.15333334), (3, 0.14)])

    def choose(scored, incumbents, settings, **kwargs):
        assert incumbents == {symbol: 1}
        assert kwargs["held_distances"][symbol] > 0
        level, weight = next(choices)
        kwargs["leverages"][symbol] = level
        return {symbol: weight}

    monkeypatch.setattr(sim.fa_core, "select_portfolio", choose)
    with sessions.begin() as session:
        account = SimulationAccount(
            strategy=sim.CORR_SWING, started=opened, evaluated=opened, realized=D(0), status="RUNNING"
        )
        profile = sim.fa_core.exit_profile(
            0.03, sim.config(sim.CORR_SWING), D(100), entry_time=opened, signed_quantity=D(2)
        )
        session.add_all(
            [
                account,
                SimulationTrade(
                    strategy=sim.CORR_SWING,
                    symbol=symbol,
                    opened=opened,
                    quantity=D(2),
                    entry=D(100),
                    stage=0,
                    profile={
                        **profile,
                        "mark_price": "100",
                        "mark_time": opened,
                        "leverage": 2,
                    },
                ),
            ]
        )
        sim.publish_allocation(session, sim.CORR_SWING, opened)
    for i, expected_units in enumerate([D(4), D("4.6000002"), D("4.6000002")]):
        boundary = end + i * 720 * sim.MINUTE
        now = boundary + 20_000
        snap = _make_trending_snapshot(symbol, boundary, slope=0.0)
        snap["quote"] = {"price": 100.0, "timestamp": now}
        with sessions.begin() as session:
            sim.advance_portfolio(session, sim.CORR_SWING, {symbol: snap}, now)
            sim.publish_allocation(session, sim.CORR_SWING, now)
            account = session.get(SimulationAccount, sim.CORR_SWING)
            row = session.scalar(select(SimulationTrade).where(SimulationTrade.closed.is_(None)))
            assert row.quantity == 2 and D(row.profile["flex_units"]) == expected_units
            target = account.allocation["flexible_targets"][symbol]
            assert target["leverage"] == 3 and target["rebalance"]
            assert abs(D(target["weight"]) * 30 - expected_units) < D("1e-24")
            assert bool(target.get("hold_quantity")) == (i == 0)
            assert target["qty_revision"] == (now if i < 2 else now - 720 * sim.MINUTE)
            assert account.allocation["targets"][symbol]["qty_revision"] == opened
            # A subsequent ordinary quote inside the same window retains the decision and quantity revision.
            snap["quote"]["timestamp"] = now + 5000
            sim.advance_portfolio(session, sim.CORR_SWING, {symbol: snap}, now + 5000)
            sim.publish_allocation(session, sim.CORR_SWING, now + 5000)
            assert account.allocation["flexible_targets"][symbol]["qty_revision"] == target["qty_revision"]
    engine.dispose()


def test_first_v3_m02_publication_preserves_legacy_holding_instruction():
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    symbol = "BTCUSDT"
    with _prod_session_factory(engine).begin() as session:
        target = {"weight": ".2", "leverage": 2, "price": "100", "stop_price": "95", "qty_revision": 100}
        account = SimulationAccount(
            strategy=sim.CORR_SWING,
            started=50,
            decision=100,
            evaluated=200,
            realized=D(0),
            status="RUNNING",
            allocation={"revision": 100, "decision": 100, "quantities": {symbol: "2"}, "targets": {symbol: target}},
        )
        session.add_all(
            [
                account,
                SimulationTrade(
                    strategy=sim.CORR_SWING,
                    symbol=symbol,
                    opened=100,
                    quantity=D(2),
                    entry=D(100),
                    stage=0,
                    profile={
                        "stop_price": "95",
                        "mark_price": "101",
                        "leverage": 2,
                    },
                ),
            ]
        )
        sim.publish_allocation(session, sim.CORR_SWING, 200)
        assert account.allocation["flexible_targets"][symbol] == target
    engine.dispose()


@pytest.mark.parametrize("side", [1, -1])
def test_turtle_funding_blocks_crowding_and_persists_partial(side):
    from finance_analysis.contracts.metrics import DAY

    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    sessions = _prod_session_factory(engine)
    day = 365 * DAY
    symbol = "BTCUSDT"
    end = day + sim.MINUTE
    snap = _channel_snapshot(end, side, 100 + side * 2)
    snap["funding_history"] = [dict(timestamp=t, rate=side * 0.0002) for t in range(day - 8 * DAY, day, 8 * HOUR)]
    with sessions.begin() as session:
        sim.advance_portfolio(session, sim.TURTLE, {symbol: snap}, end + 1000)
        assert not session.scalar(select(SimulationTrade))
    end += sim.MINUTE
    snap = _channel_snapshot(end, side, 100 + side * 2)
    snap["funding_history"] = [dict(timestamp=day, rate=side * 0.001)]
    with sessions.begin() as session:
        sim.advance_portfolio(session, sim.TURTLE, {symbol: snap}, end + 1000)
        sim.publish_allocation(session, sim.TURTLE, end + 1000)
        trade = session.scalar(select(SimulationTrade))
        assert trade.profile["units"] == 1
        original = D(trade.profile["flex_units"])
    price = 100 + side * 14
    for offset in (5000, 10000):
        now = end + offset
        with sessions.begin() as session:
            snap["quote"] = dict(price=price, timestamp=now)
            sim.advance_portfolio(session, sim.TURTLE, {symbol: snap}, now)
            sim.publish_allocation(session, sim.TURTLE, now)
            account = session.get(SimulationAccount, sim.TURTLE)
            assert D(account.signal_state["flex_wallet"]) == 1000 + abs(original) * D(".3") * 12
            for prefix in ("", "flexible_"):
                target = account.allocation[prefix + "targets"][symbol]
                assert target["guarded"] and float(target["reduce_fraction"]) == pytest.approx(0.3)
            assert len(list(session.scalars(select(SimulationTrade)))) == 2


def test_turtle_flexible_margin_stress_does_not_cross_liquidate_fixed():
    from finance_analysis.crypto_strategy.turtle import _margin_breached

    trade = SimulationTrade(
        symbol="BTCUSDT", quantity=D(5), entry=D(100), profile=dict(mark_price="100", flex_units="22", leverage=5)
    )
    prices = {trade.symbol: D(54)}
    assert not _margin_breached({trade.symbol: trade}, D(1000), prices)
    assert _margin_breached({trade.symbol: trade}, D(1000), prices, flexible=True)
    assert trade.profile["isolated_touch"]


@pytest.mark.parametrize("fresh_beta", [True, False], ids=["beta-entry", "alpha-tp1"])
def test_dual_guard_tracks_same_side_sleeves_on_trades_and_stop_updates(fresh_beta):
    from finance_analysis.crypto_strategy.execution import order_delta

    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    symbol = "BTCUSDT"
    strategy = sim.DUAL_ALPHA_BETA
    rule = {"filters": [{"filterType": "LOT_SIZE", "stepSize": ".001"}]}
    alpha = dict(qty="1", leverage=1, mark_px="100", stop_px="95", stage=int(fresh_beta))
    beta = dict(qty="1", leverage=1, mark_px="100", stop_px="90", stage=0)
    with _prod_session_factory(engine).begin() as session:
        account = SimulationAccount(strategy=strategy, started=100, realized=D(0), status="RUNNING")
        trade = SimulationTrade(strategy=strategy, symbol=symbol, opened=100, entry=D(100), profile={})
        session.add_all([account, trade])

        def publish(now, include_beta=True):
            sleeves = {
                "alpha": {"positions": {symbol: dict(alpha)}},
                "beta": {"positions": {symbol: dict(beta)} if include_beta else {}},
            }
            account.signal_state = {"sleeves": sleeves}
            account.evaluated = now
            trade.quantity = D(alpha["qty"]) + (D(beta["qty"]) if include_beta else 0)
            sim.dual_alpha_beta._apply_fill_events_to_net_trades(session, account, [trade], [], sleeves, {}, now)
            sim.publish_allocation(session, strategy, now)
            return [account.allocation[k][symbol] for k in ("targets", "flexible_targets")]

        initial = publish(100, include_beta=not fresh_beta)
        assert all(t.get("guarded", False) == fresh_beta for t in initial)
        if not fresh_beta:
            alpha.update(qty=".6", stage=1, tp1_time=200, tp1_done=True)
        for target in publish(200):
            assert "guarded" not in target
            assert D(target.get("reduce_fraction", 0)) == (0 if fresh_beta else D(".2"))
            delta, reducing, _ = order_delta(
                D(1),
                D(target["weight"]),
                sim.INITIAL_EQUITY,
                D(100),
                rule,
                1,
                guarded=target.get("guarded"),
                reduce_fraction=target.get("reduce_fraction"),
            )
            assert (delta, reducing) == ((1, False) if fresh_beta else (D("-.2"), True))

        beta.update(stop_px="92")
        assert all("guarded" not in t for t in publish(300))
        beta.update(stop_px="94", stage=1)
        assert all(t["guarded"] for t in publish(400))
        assert account.allocation["revision"] == 200
        beta.update(qty=".6", tp1_done=True, tp1_time=500)
        assert all(t["guarded"] for t in publish(500))
    engine.dispose()
