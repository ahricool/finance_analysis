from decimal import Decimal

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from finance_analysis.crypto_strategy import simulation as sim
from finance_analysis.database.models.contracts import FuturesContract
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade

D = Decimal


def _prod_session_factory(engine):
    """Match production `DatabaseManager._SessionLocal` (`autoflush=False`, `expire_on_commit=False`)."""
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def _init_sim_schema(engine, symbols=("BTCUSDT", "ETHUSDT", "NVDAUSDT", "SOXLUSDT", "XAUUSDT", "CLUSDT", "SOLUSDT")):
    for model in (FuturesContract, SimulationAccount, SimulationTrade):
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
    _init_sim_schema(engine, ("ETHUSDT", "BTCUSDT"))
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
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end = 20_000 * 240 * sim.MINUTE
    now = end + 20_000
    snapshots = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end, side=1, base=100.0, slope=0.00007),
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", end, side=1, base=200.0, slope=0.00005),
        "NVDAUSDT": _make_trending_snapshot("NVDAUSDT", end, side=-1, base=150.0, slope=0.00006),
        "SOXLUSDT": _make_trending_snapshot("SOXLUSDT", end, side=1, base=50.0, slope=0.00008),
    }

    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snapshots, now)
        sim.advance_portfolio(session, "fa_core_growth_155x", snapshots, now)

    with ProdSession() as session:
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

    # Advance post-fill closed 1m bar (`t_peak = end + 60_000`, finalized at `t_peak + 60_000`), then retrace
    peak_px = round(entry_px * 1.18, 4)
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
        sim.advance_portfolio(session, "fa_core_elite_1x", snapshots_peak, t_after_close)
        btc_pos = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.symbol == "BTCUSDT",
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
        sim.advance_portfolio(session, "fa_core_elite_1x", snapshots_retrace, t_after_close + 5000)
        btc_pos = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.symbol == "BTCUSDT",
        ))
        assert btc_pos.closed == t_after_close + 5000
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
    with ProdSession() as session, session.begin():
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


def test_autoflush_false_same_tick_and_restart_window_stop_cooldown():
    """Review #2: under production autoflush=False, same-tick and post-restart same-window stops never reopen."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end0 = 21_000 * 240 * sim.MINUTE
    snaps0 = {
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end0, side=1, base=100.0, slope=0.00007),
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", end0, side=1, base=200.0, slope=0.00006),
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snaps0, end0 + 20_000)

    # Window 1 (`end1`): BTC crashes on live quote at `end1 + 20_000` (same tick as rebalance!) while bars < end1 stayed bullish
    end1 = end0 + 240 * sim.MINUTE
    btc_bull = _make_trending_snapshot("BTCUSDT", end1, side=1, base=100.0, slope=0.00007)
    eth_bull = _make_trending_snapshot("ETHUSDT", end1, side=1, base=200.0, slope=0.00006)
    snaps1 = {
        "BTCUSDT": {**btc_bull, "quote": {"price": 85.0, "timestamp": end1 + 20_000, "funding_rate": 0.0001}},
        "ETHUSDT": eth_bull,
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snaps1, end1 + 20_000)

    with ProdSession() as session:
        btc_rows = list(session.scalars(select(SimulationTrade).where(
            SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.symbol == "BTCUSDT",
        )))
        assert len(btc_rows) == 1 and btc_rows[0].closed == end1 + 20_000
        assert btc_rows[0].reason in {"STOP_LOSS", "INITIAL_STOP"}

    # Window 2 (`end2`): ETH stops at `end2 + 5_000` (before 15s rebalance window), session commits/restarts,
    # then at `end2 + 25_000` ETH has bullish bars & recovered quote -> must remain cooled down for `end2`.
    end2 = end1 + 240 * sim.MINUTE
    with ProdSession() as session, session.begin():
        eth_open = session.scalar(select(SimulationTrade).where(
            SimulationTrade.strategy == "fa_core_elite_1x",
            SimulationTrade.symbol == "ETHUSDT",
            SimulationTrade.closed.is_(None),
        ))
        crash_px = float(eth_open.entry) * 0.85
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "ETHUSDT": {"symbol": "ETHUSDT", "quote": {"price": crash_px, "timestamp": end2 + 5_000}, "bars": [], "daily": []},
        }, end2 + 5_000)

    snaps2_rebalance = {
        "ETHUSDT": _make_trending_snapshot("ETHUSDT", end2, side=1, base=200.0, slope=0.00007),
        "XAUUSDT": _make_trending_snapshot("XAUUSDT", end2, side=1, base=2500.0, slope=0.00007),
    }
    snaps2_rebalance["ETHUSDT"]["quote"]["timestamp"] = end2 + 25_000
    snaps2_rebalance["XAUUSDT"]["quote"]["timestamp"] = end2 + 25_000
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", snaps2_rebalance, end2 + 25_000)

    with ProdSession() as session:
        open_syms = set(session.scalars(select(SimulationTrade.symbol).where(
            SimulationTrade.strategy == "fa_core_elite_1x", SimulationTrade.closed.is_(None),
        )))
        assert "ETHUSDT" not in open_syms
        assert "XAUUSDT" in open_syms


def test_max_loss_persists_across_waiting_quote_and_liquidates_remaining_legs():
    """Review #4: WAITING_QUOTE must never overwrite MAX_LOSS while unclosed legs await fresh quotes."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    t0 = 10_000_000
    with ProdSession() as session, session.begin():
        session.add(SimulationAccount(
            strategy="fa_core_elite_1x", started=t0, evaluated=t0, realized=D("0"), status="RUNNING",
        ))
        # Combined loss (-20 on BTC + -240 on NVDA = -260) breaches max_loss=250 even though BTC alone only realizes -20
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="BTCUSDT", opened=t0,
            quantity=D("2"), entry=D("100"), stage=0,
            profile={"mark_price": "100", "mark_time": t0},
        ))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="NVDAUSDT", opened=t0,
            quantity=D("12"), entry=D("100"), stage=0,
            profile={"mark_price": "80", "mark_time": t0},
        ))

    # Tick 1: BTC drops to 90 (realizes -20), NVDA has no fresh quote (floating -240 from last mark -> total -260 <= -250)
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 90, "timestamp": t0 + 5_000}, "bars": [], "daily": []},
        }, t0 + 5_000)

    with ProdSession() as session:
        acct = session.get(SimulationAccount, "fa_core_elite_1x")
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        assert acct.status == "MAX_LOSS" and acct.realized == D("-20")
        assert nvda.closed is None and nvda.profile.get("pending_exit_reason") == "MAX_LOSS"

    # Tick 2: complete quote outage -> must NOT overwrite MAX_LOSS with WAITING_QUOTE
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {}, t0 + 10_000)

    with ProdSession() as session:
        assert session.get(SimulationAccount, "fa_core_elite_1x").status == "MAX_LOSS"

    # Tick 3 (after restart): NVDA quote recovers and bounces to 105 (+60 profit, so net +40 > -250),
    # yet durable MAX_LOSS liquidation intent MUST still close NVDA and keep account halted.
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 105, "timestamp": t0 + 15_000}, "bars": [], "daily": []},
        }, t0 + 15_000)

    with ProdSession() as session:
        acct = session.get(SimulationAccount, "fa_core_elite_1x")
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        assert acct.status == "MAX_LOSS"
        assert nvda.closed == t0 + 15_000 and nvda.reason == "MAX_LOSS" and nvda.profit == D("60")
        assert acct.realized == D("40")


def test_portfolio_weight_rebalance_trim_add_and_unscoreable_incumbent_preserved(monkeypatch):
    """Review #5 & #6: resize same-direction incumbents (40%->5% trim & 10%->40% add) and never TREND_EXIT unscoreable legs."""
    engine = create_engine("sqlite://")
    _init_sim_schema(engine)
    ProdSession = _prod_session_factory(engine)

    end1 = 22_000 * 240 * sim.MINUTE
    now1 = end1 + 20_000
    btc_snap = _make_trending_snapshot("BTCUSDT", end1, side=1, base=100.0, slope=0.00007)
    btc_snap["quote"] = {"price": 110.0, "timestamp": now1, "funding_rate": 0.0001}
    xau_snap = _make_trending_snapshot("XAUUSDT", end1, side=1, base=2000.0, slope=0.00007)
    xau_snap["quote"] = {"price": 2000.0, "timestamp": now1, "funding_rate": 0.0001}
    # ETHUSDT is held and has a fresh quote, but its minute bars are missing (`bars=[]`) -> unscoreable!
    eth_unscoreable = {
        "symbol": "ETHUSDT",
        "quote": {"price": 210.0, "timestamp": now1, "funding_rate": 0.0001},
        "bars": [],
        "daily": [],
    }
    # SOLUSDT is held, has complete bars, and will receive target weight 0.0 -> genuine TREND_EXIT
    sol_snap = _make_trending_snapshot("SOLUSDT", end1, side=1, base=50.0, slope=0.00005)
    sol_snap["quote"] = {"price": 52.0, "timestamp": now1, "funding_rate": 0.0}

    with ProdSession() as session, session.begin():
        session.add(SimulationAccount(
            strategy="fa_core_elite_1x", started=end1 - 100_000, evaluated=end1 - 50_000,
            realized=D("0"), status="RUNNING",
        ))
        # BTC held at 40% ($400 entry -> 4 units @ 100, now worth $440 at px=110)
        btc_prof = sim.fa_core.exit_profile(0.03, sim.config("fa_core_elite_1x"), D("100"),
                                            entry_time=end1 - 100_000, signed_quantity=D("4"))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="BTCUSDT", opened=end1 - 100_000,
            quantity=D("4"), entry=D("100"), stage=1,
            profile={**btc_prof, "peak_price": "112", "stop_price": "101.05", "mark_price": "100", "mark_time": end1 - 50_000},
        ))
        # ETH held at $100 (0.5 units @ 200, now worth $105 at px=210), missing bars -> must NOT be closed!
        eth_prof = sim.fa_core.exit_profile(0.03, sim.config("fa_core_elite_1x"), D("200"),
                                            entry_time=end1 - 100_000, signed_quantity=D("0.5"))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="ETHUSDT", opened=end1 - 100_000,
            quantity=D("0.5"), entry=D("200"), stage=0,
            profile={**eth_prof, "mark_price": "200", "mark_time": end1 - 50_000},
        ))
        # SOL held at $100 (2 units @ 50, now worth $104 at px=52), scoreable & omitted from targets -> TREND_EXIT
        sol_prof = sim.fa_core.exit_profile(0.03, sim.config("fa_core_elite_1x"), D("50"),
                                            entry_time=end1 - 100_000, signed_quantity=D("2"))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="SOLUSDT", opened=end1 - 100_000,
            quantity=D("2"), entry=D("50"), stage=0,
            profile={**sol_prof, "mark_price": "50", "mark_time": end1 - 50_000},
        ))

    # Pre-rebalance equity at current quotes: 1000 + 4*(110-100) + 0.5*(210-200) + 2*(52-50) = 1000 + 40 + 5 + 4 = 1049
    monkeypatch.setattr(sim.fa_core, "select_portfolio", lambda *_, **__: {"BTCUSDT": 0.05, "XAUUSDT": 0.35})
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": btc_snap,
            "ETHUSDT": eth_unscoreable,
            "SOLUSDT": sol_snap,
            "XAUUSDT": xau_snap,
        }, now1)

    with ProdSession() as session:
        acct = session.get(SimulationAccount, "fa_core_elite_1x")
        eth_row = session.scalar(select(SimulationTrade).where(
            SimulationTrade.symbol == "ETHUSDT", SimulationTrade.closed.is_(None),
        ))
        sol_row = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "SOLUSDT"))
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

    # Next 4h boundary: test ADD (5% -> 40%) on BTCUSDT at px = 115, verifying weighted-average entry & stop preservation
    end2 = end1 + 240 * sim.MINUTE
    now2 = end2 + 20_000
    btc_snap2 = _make_trending_snapshot("BTCUSDT", end2, side=1, base=105.0, slope=0.00007)
    btc_snap2["quote"] = {"price": 115.0, "timestamp": now2, "funding_rate": 0.0001}
    monkeypatch.setattr(sim.fa_core, "select_portfolio", lambda *_, **__: {"BTCUSDT": 0.40, "XAUUSDT": 0.35})
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": btc_snap2,
            "ETHUSDT": {**eth_unscoreable, "quote": {"price": 210.0, "timestamp": now2}},
            "XAUUSDT": {**xau_snap, "bars": _make_trending_snapshot("XAUUSDT", end2, side=1, base=2000.0)["bars"],
                        "quote": {"price": 2000.0, "timestamp": now2}},
        }, now2)

    with ProdSession() as session:
        acct2 = session.get(SimulationAccount, "fa_core_elite_1x")
        btc_scaled = session.scalar(select(SimulationTrade).where(
            SimulationTrade.symbol == "BTCUSDT", SimulationTrade.closed.is_(None),
        ))
        assert btc_scaled.quantity * D("115") > D("400")
        assert D("100") < btc_scaled.entry < D("115")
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

    end = 23_000 * 240 * sim.MINUTE
    opened = end + 20_000
    cfg = sim.config("fa_core_elite_1x")

    with ProdSession() as session, session.begin():
        session.add(SimulationAccount(
            strategy="fa_core_elite_1x", started=opened, evaluated=opened, realized=D("0"), status="RUNNING",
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
            strategy="fa_core_elite_1x", symbol="BTCUSDT", opened=opened,
            quantity=D("2"), entry=D("100"), stage=0, profile=long_prof,
        ))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="NVDAUSDT", opened=opened,
            quantity=D("-2"), entry=D("200"), stage=0, profile=short_prof,
        ))

    # Tick 1 (`opened + 5s`): pre-fill bar `end - MINUTE` closed at 125 (+25%!) while current quote is 101 -> MUST stay stage 0 & open!
    prefill_bar = {
        "timestamp": end - sim.MINUTE, "open": 100.0, "high": 126.0, "low": 100.0,
        "close": 125.0, "volume": 10.0, "turnover": 1250.0, "closed": True,
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 101.0, "timestamp": opened + 5_000}, "bars": [prefill_bar], "daily": []},
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 199.0, "timestamp": opened + 5_000}, "bars": [], "daily": []},
        }, opened + 5_000)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        assert btc.closed is None and btc.stage == 0 and D(btc.profile["peak_price"]) == D("100")

    # Review #11: Regressed quote (`opened + 2_000 < opened + 5_000`) at crash price 70.0 (within 15s of `opened + 10_000`)
    # MUST be rejected by ALL execution paths (neither STOP_LOSS nor MAX_LOSS may trigger!)
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 70.0, "timestamp": opened + 2_000}, "bars": [], "daily": []},
        }, opened + 10_000)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        acct = session.get(SimulationAccount, "fa_core_elite_1x")
        assert btc.closed is None and acct.status == "WAITING_QUOTE"

    # Review #8 (multi-bar missed peak) & Review #9 (climax tightening persisted across restart for BOTH LONG & SHORT):
    # Feed 2 post-fill bars where the FIRST bar (`end`) hit extreme Tier-2 peak (`120` for BTC long, `160` for NVDA short)
    # and the SECOND bar (`end + MINUTE`) already pulled back (`116` / `166`), PLUS 24*15m climax history (`meso_ext >= 3.2`).
    climax_long_bars = []
    climax_short_bars = []
    base_start = end + 2 * sim.MINUTE - 360 * sim.MINUTE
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
        {"timestamp": end, "open": 100.0, "high": 120.5, "low": 100.0, "close": 120.0, "volume": 20.0, "turnover": 2400.0, "closed": True},
        {"timestamp": end + sim.MINUTE, "open": 120.0, "high": 120.0, "low": 115.5, "close": 116.0, "volume": 20.0, "turnover": 2320.0, "closed": True},
    ])
    climax_short_bars.extend([
        {"timestamp": end, "open": 200.0, "high": 200.0, "low": 159.5, "close": 160.0, "volume": 20.0, "turnover": 3200.0, "closed": True},
        {"timestamp": end + sim.MINUTE, "open": 160.0, "high": 166.5, "low": 160.0, "close": 166.0, "volume": 20.0, "turnover": 3320.0, "closed": True},
    ])
    t_eval = end + 2 * sim.MINUTE + 5_000
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 116.5, "timestamp": t_eval}, "bars": climax_long_bars, "daily": []},
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 164.5, "timestamp": t_eval}, "bars": climax_short_bars, "daily": []},
        }, t_eval)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        # Intermediate peaks (120.0 & 160.0) were captured despite not being the final bar!
        assert btc.stage == 2 and D(btc.profile["peak_price"]) == D("120")
        assert nvda.stage == 2 and D(nvda.profile["peak_price"]) == D("160")
        # Climax stop (~0.7 * 0.0465 = 3.255% from peak): BTC floor ~116.094 > non-climax 114.42; NVDA ceil ~165.208 < non-climax 167.44
        btc_climax_stop = D(btc.profile["stop_price"])
        nvda_climax_stop = D(nvda.profile["stop_price"])
        assert btc_climax_stop > D("115.8")
        assert nvda_climax_stop < D("165.8")

    # Restart session & clear climax (`bars=[]`), then feed marks (`115.5` for BTC, `166.0` for NVDA) that ONLY breach the
    # persisted climax stop (would NOT breach loosened non-climax trail `114.42` / `167.44`!). Both MUST trigger RATCHET_TRAIL!
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", {
            "BTCUSDT": {"symbol": "BTCUSDT", "quote": {"price": 115.5, "timestamp": t_eval + 5_000}, "bars": [], "daily": []},
            "NVDAUSDT": {"symbol": "NVDAUSDT", "quote": {"price": 166.0, "timestamp": t_eval + 5_000}, "bars": [], "daily": []},
        }, t_eval + 5_000)

    with ProdSession() as session:
        btc = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "BTCUSDT"))
        nvda = session.scalar(select(SimulationTrade).where(SimulationTrade.symbol == "NVDAUSDT"))
        assert btc.closed == t_eval + 5_000 and btc.reason == "RATCHET_TRAIL"
        assert nvda.closed == t_eval + 5_000 and nvda.reason == "RATCHET_TRAIL"


def test_delete_contract_blocks_open_simulation_position_409_and_prevents_race():
    """Review #12: deleting a contract with open simulation trade returns 409; unrelated PaperIntent does not block."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from finance_analysis.database.models.minute_forecast import MinuteForecastPreference
    from finance_analysis.database.models.paper_trade import PaperIntent
    from finance_analysis.interfaces.api.deps import get_db, require_admin
    from finance_analysis.interfaces.api.v1.endpoints import crypto

    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (FuturesContract, SimulationAccount, SimulationTrade, MinuteForecastPreference, PaperIntent):
        model.__table__.create(engine)
    ProdSession = _prod_session_factory(engine)

    with ProdSession() as session, session.begin():
        session.add(FuturesContract(symbol="NVDAUSDT", category="EQUITY", underlying_symbol="NVDA.US"))
        session.add(FuturesContract(symbol="BTCUSDT", category="COIN", underlying_symbol="BTC.CRYPTO"))
        session.add(SimulationAccount(
            strategy="fa_core_elite_1x", started=1, evaluated=2, realized=D("0"), status="RUNNING",
        ))
        session.add(SimulationTrade(
            strategy="fa_core_elite_1x", symbol="NVDAUSDT", opened=1, quantity=D("2"), entry=D("120"), stage=0,
        ))
        # Unrelated Demo manual order must NOT block contract deletion once simulation trade closes
        session.add(PaperIntent(
            id="demo-manual-1", symbol="NVDAUSDT", action="MANUAL", payload={"reduce_only": False}, status="QUEUED",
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
    end = 24_000 * 240 * sim.MINUTE
    now = end + 20_000
    stale_universe_snaps = {
        "NVDAUSDT": _make_trending_snapshot("NVDAUSDT", end, side=1, base=130.0, slope=0.00008),
        "BTCUSDT": _make_trending_snapshot("BTCUSDT", end, side=1, base=100.0, slope=0.00006),
    }
    with ProdSession() as session, session.begin():
        sim.advance_portfolio(session, "fa_core_elite_1x", stale_universe_snaps, now)

    with ProdSession() as session:
        open_syms = set(session.scalars(select(SimulationTrade.symbol).where(SimulationTrade.closed.is_(None))))
        assert "NVDAUSDT" not in open_syms
        assert "BTCUSDT" in open_syms
    engine.dispose()
