from decimal import Decimal

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from finance_analysis.crypto_strategy import simulation as sim
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

D = Decimal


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
        for table in (SimulationAccount.__table__, SimulationTrade.__table__):
            assert set(table.columns.keys()) == {c["name"] for c in inspect(connection).get_columns(table.name)}
        module.downgrade()
        assert inspect(connection).get_table_names() == []


def test_confirmed_inputs_and_real_ema_decision():
    now = 400 * sim.MINUTE + 20_000
    end = 400 * sim.MINUTE
    bars = [{"closed": True, "timestamp": t, "close": 100 if t < end - sim.MINUTE else 101}
            for t in range(0, end, sim.MINUTE)]
    rows = sim.confirmed([*bars, {"closed": True, "timestamp": end},
                          {"closed": False, "timestamp": end - sim.MINUTE}], now)
    assert rows == bars
    assert sim.decision("ema_cross", sim.config("ema_cross"), sim.MarketTick(now, sim.D(101), rows, []))[:2] == (
        end, "LONG",
    )
    assert sim.decision("ema_cross", sim.config("ema_cross"), sim.MarketTick(now, sim.D(101), rows[:-2], [])) is None


def test_independent_accounts_restart_stale_quotes_and_stop_without_bars(monkeypatch):
    engine = create_engine("sqlite://")
    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)
    now = sim.PERIOD + 20_000
    bars = [{"timestamp": sim.PERIOD - sim.MINUTE}]
    monkeypatch.setattr(sim, "decision", lambda strategy, *_: (
        sim.PERIOD, "SHORT" if strategy == "ema_cross" else "LONG", {}))
    with Session(engine) as session, session.begin():
        for strategy in ("ema_cross", "perpetual_drive"):
            sim.advance(session, strategy, bars, [], {"price": 100, "timestamp": now}, now)
    with Session(engine) as session, session.begin():
        sim.advance(session, "ema_cross", bars, [], {"price": 110, "timestamp": now - 50000}, now + 5000)
        assert session.get(SimulationAccount, "ema_cross").status == "WAITING_QUOTE"
        sim.advance(session, "ema_cross", [], [], {"price": 102, "timestamp": now + 10000}, now + 10000)
        sim.advance(session, "ema_cross", bars, [], {"price": 102, "timestamp": now + 15000}, now + 15000)
    with Session(engine) as session:
        trades = session.scalars(select(SimulationTrade).order_by(SimulationTrade.id)).all()
        assert len(trades) == 2
        assert trades[0].profit == -2 and trades[0].reason == "STOP_LOSS"
        assert trades[1].closed is None
        assert session.get(SimulationAccount, "perpetual_drive").realized == 0


def test_multi_contract_portfolio_simulation_ratchet_and_wrapper_policy():
    engine = create_engine("sqlite://")
    SimulationAccount.__table__.create(engine)
    SimulationTrade.__table__.create(engine)

    end = 20_000 * 240 * sim.MINUTE
    now = end + 20_000
    snapshots = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end, side=1, base=100.0, slope=0.00007),
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", end, side=1, base=200.0, slope=0.00005),
        "NVDAUSDT": _make_trending_snapshot("NVDAUSDT", end, side=-1, base=150.0, slope=0.00006),
        "SOXLUSDT": _make_trending_snapshot("SOXLUSDT", end, side=1, base=50.0, slope=0.00008),
    }

    with Session(engine) as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snapshots, now)
        sim.advance_portfolio(session, "fa_core_growth_155x", snapshots, now)

    with Session(engine) as session:
        elite_trades = list(session.scalars(
            select(SimulationTrade).where(SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.closed.is_(None))
        ))
        growth_trades = list(session.scalars(
            select(SimulationTrade).where(SimulationTrade.strategy == "fa_core_growth_155x", SimulationTrade.closed.is_(None))
        ))
        assert 1 <= len(elite_trades) <= 3
        assert 1 <= len(growth_trades) <= 3
        # Primary-14 growth preset must never open a 3x leveraged ETF wrapper
        assert all(t.symbol != "SOXLUSDT" for t in growth_trades)
        elite_gross = sum(abs(t.quantity) * t.entry for t in elite_trades)
        growth_gross = sum(abs(t.quantity) * t.entry for t in growth_trades)
        assert elite_gross <= D("1000.01")
        assert growth_gross <= D("1550.01")
        btc_pos = next(t for t in elite_trades if t.symbol == "BTCUSDT")
        entry_px = float(btc_pos.entry)

    # Advance closed 1m bar well past Tier-2 trigger (+15%), then retrace on 5s quote without bars
    peak_px = round(entry_px * 1.18, 4)
    t_peak = end + 60_000
    snapshots_peak = {
        sym: {
            **snap,
            "quote": {"price": peak_px if sym == "BTCUSDT" else snap["quote"]["price"], "timestamp": t_peak + 5000},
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
    with Session(engine) as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snapshots_peak, t_peak + 5000)
        btc_pos = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.symbol == "BTCUSDT",
        ))
        assert btc_pos.stage == 2

    retrace_px = round(entry_px * 1.04, 4)
    snapshots_retrace = {
        sym: {
            **snap,
            "bars": [],
            "quote": {"price": retrace_px if sym == "BTCUSDT" else snap["quote"]["price"], "timestamp": t_peak + 10_000},
        }
        for sym, snap in snapshots.items()
    }
    with Session(engine) as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snapshots_retrace, t_peak + 10_000)
        btc_pos = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.symbol == "BTCUSDT",
        ))
        assert btc_pos.closed == t_peak + 10_000
        assert btc_pos.reason == "RATCHET_TRAIL"
        assert btc_pos.profit > 0

    # At next 4h boundary, verify slot cap <= top_k even if one surviving position has a stale quote
    next_end = end + 240 * sim.MINUTE
    next_now = next_end + 25_000
    stale_nvda_snaps = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", next_end, side=1, base=110.0, slope=0.00007),
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", next_end, side=1, base=210.0, slope=0.00005),
        "XAUUSDT": _make_trending_snapshot("XAUUSDT", next_end, side=1, base=2600.0, slope=0.00006),
        "CLUSDT": _make_trending_snapshot("CLUSDT", next_end, side=1, base=70.0, slope=0.00006),
        "NVDAUSDT": {**snapshots["NVDAUSDT"], "quote": {"price": 140.0, "timestamp": next_now - 60_000}},
    }
    with Session(engine) as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", stale_nvda_snaps, next_now)
        open_after = list(session.scalars(
            select(SimulationTrade).where(SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.closed.is_(None))
        ))
        assert len(open_after) <= 3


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
        session.add(SimulationAccount(strategy="ema_cross", started=1, evaluated=2, realized=5,
                                      price=98, quote_time=2, status="RUNNING"))
        session.add(SimulationTrade(strategy="ema_cross", symbol="ETHUSDT", opened=1, quantity=-1,
                                    entry=100, stage=0))
        session.add(SimulationAccount(strategy="fa_core_elite_1x", started=1, evaluated=2, realized=10,
                                      price=200, quote_time=2, status="RUNNING"))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="BTCUSDT", opened=1, quantity=D("2"),
            entry=D("100"), stage=1, profile={"mark_price": "105", "mark_time": 2},
        ))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="XAUUSDT", opened=1, quantity=D("-1"),
            entry=D("50"), stage=0, profile={"mark_price": "47", "mark_time": 2},
        ))
        # Add 22 closed trades to prove open positions older than limit(20) still count in equity
        for idx in range(22):
            session.add(SimulationTrade(
                strategy="fa_core_elite_1x", symbol="SOLUSDT", opened=10 + idx, closed=20 + idx,
                quantity=D("1"), entry=D("10"), exit=D("10"), profit=D("0"), reason="TREND_EXIT", stage=0,
            ))

    app = FastAPI()
    app.include_router(simulation_router, prefix="/crypto/simulation")
    response = TestClient(app).get("/crypto/simulation")
    assert response.status_code == 200
    by_key = {item["strategy"]: item for item in response.json()["items"]}
    assert set(by_key) == set(sim.CATALOG)

    ema = by_key["ema_cross"]
    drive = by_key["perpetual_drive"]
    elite = by_key["fa_core_elite_1x"]
    assert (ema["status"], ema["unrealized"], ema["equity"]) == ("STALE", 2, 1007)
    assert ema["trades"][0]["quantity"] == -1 and ema["trades"][0]["symbol"] == "ETHUSDT"
    assert drive["status"] == "WAITING" and drive["equity"] is None and drive["trades"] == []
    # BTC unrealized = +10, XAU short unrealized = +3 -> total unrealized = +13, realized = +10 -> equity = 1023
    assert (elite["unrealized"], elite["equity"]) == (13, 1023)
    assert len(elite["open_positions"]) == 2
