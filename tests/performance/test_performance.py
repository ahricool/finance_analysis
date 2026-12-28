import csv
from pathlib import Path
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from finance_analysis.crypto_strategy.catalog import CATALOG, DUAL_ALPHA_BETA, RESEARCH_ROUND
from finance_analysis.database.models.crypto_strategy import CryptoStrategyPeriod, ContractExecution
from finance_analysis.database.models.crypto_simulation import SimulationAccount, SimulationTrade, SimulationFunding
from finance_analysis.database.models.contracts import FuturesDailyBar, FuturesContract
from finance_analysis.database.models.intraday_simulation import IntradaySimulationTrade
from finance_analysis.database.models.paper_trade import PaperExchangeRecord, PaperAccountSnapshot
from finance_analysis.database.models.stock_strategies import StockStrategyDay
from finance_analysis.database.models.stock import Instrument, StockDaily
from finance_analysis.interfaces.api.v1.endpoints.performance import router, require_current_user, get_db
from finance_analysis.performance import service, backtest
from finance_analysis.performance.metrics import Trade, calculate
from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES

start = datetime(2026, 1, 1, tzinfo=UTC)
end = start + timedelta(days=60)
key = DUAL_ALPHA_BETA
symbol = "BTCUSDT"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    for model in (
        SimulationAccount,
        SimulationTrade,
        SimulationFunding,
        CryptoStrategyPeriod,
        ContractExecution,
        FuturesContract,
        FuturesDailyBar,
        PaperExchangeRecord,
        PaperAccountSnapshot,
        Instrument,
        StockDaily,
        StockStrategyDay,
        IntradaySimulationTrade,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_metrics_mid_window_costs_and_attribution():
    trades = [
        Trade(
            symbol,
            start,
            start + timedelta(days=i),
            1,
            100,
            100 + x,
            x,
            fee=1,
            funding=-0.5,
            slippage=0.5,
            mfe=0.2,
            mae=-0.1,
        )
        for i, x in enumerate([10.5, -4.5, -4.5, 20.5], 1)
    ]
    r = calculate(reversed(trades), 100, start, end)
    assert r["pnl"] == 20 and r["rate"] == 0.2 and r["win_rate"] == 0.5
    assert r["max_drawdown"] == pytest.approx(-1 / 11)
    assert r["cagr"] == pytest.approx(1.2 ** (365 / 60) - 1)
    assert r["calmar"] == pytest.approx(r["cagr"] * 11)
    assert r["profit_factor"] == 3 and r["payoff"] == 3 and r["loss_streak"] == 2
    assert r["sharpe"] > 0 and r["expectancy"] == 5 and r["capture"] == pytest.approx(0.25)
    assert r["cost_drag"] == 0.04 and r["curve"][0]["nav"] == 1
    assert r["curve"][-1]["nav"] == 1.2
    for d in ("symbol", "regime", "side", "leverage", "holding", "entry", "exit", "distribution"):
        assert sum(x["pnl"] for x in r["groups"] if x["dimension"] == d) == 20
    one = calculate(trades, 100, trades[0].closed, trades[1].closed)
    assert one["count"] == 1 and one["profit_factor"] is None and one["sharpe"] is None
    assert calculate([], 100, start, end) is None


@pytest.mark.parametrize("strategy", list(CATALOG))
@pytest.mark.parametrize("mode", ["fixed", "flexible"])
def test_audited_research(strategy, mode):
    expected = {
        "perp_gk_exp_ccgk_early_8h_1x": (116,120), "perp_macro_squeeze_8h_1x": (169,171), "perp_vchan_semivol_8h_1x": (151,155),
        "perp_crypto5_ofi_carry_12h_1x": (135, 135),
        "perp_lead15_xs_rv_24h_1x": (338, 341),
        DUAL_ALPHA_BETA: (380, 1009),
        "tradfi_trend_recovery_4h_1x": (188, 188),
        "fa_corr_swing_12h_1x": (852, 505),
        "turtle_border_pyramid_1x": (106, 110),
        "soxl_sqbox_3h_s2_1x": (77, 77),
    }
    path = Path(backtest.__file__).parent / "ledgers" / f"{strategy}-{mode}.csv"
    with path.open(encoding="utf-8") as file:
        reader = csv.reader(file)
        assert next(reader) == ("opened closed symbol quantity entry exit gross fee funding slippage "
                                "mfe mae leverage entry_reason exit_reason regime name entry_score factor_bucket").split()
        assert all(len(r) == 19 for r in reader)
    rows = backtest.ledger("contract", strategy, mode)
    assert len(rows) == expected[strategy][mode == "flexible"]
    assert rows and all(t.entry > 0 and t.closed >= t.opened and t.mfe >= 0 >= t.mae for t in rows)
    assert all(t.symbol in CATALOG[strategy]["declared_symbols"] for t in rows)
    assert all(t.gross == pytest.approx(t.quantity * (t.exit - t.entry), abs=1e-6) for t in rows)
    last = rows[-1]
    subset = backtest.history("contract", strategy, mode, last.closed, backtest.END, last.symbol)
    assert last in subset and all(t.symbol == last.symbol for t in subset)


def stamp(hour):
    return int((start + timedelta(hours=hour)).timestamp() * 1000)


def seed(db, external=False):
    db.add(
        CryptoStrategyPeriod(id=1, environment="paper", strategy=key, actor_id=1, started_at=start, start_equity=1000)
    )
    for n, side, qty, price in [(1, "SELL", 2, 100), (3, "BUY", 1, 90), (4, "BUY", 1, 110)]:
        at = start + timedelta(hours=n)
        command = dict(
            strategy=key,
            filled=str(qty), equity="1000",
            order=dict(side=side),
            mode="flexible",
            version=RESEARCH_ROUND,
            reduce_only=n > 1,
            leverage=4,
            reference=price + (-1 if n > 1 else 1),
            exchange_id=str(n),
        )
        if n == 4:
            command.update(child_id=str(n), exchange_id="algo")
            command["order"]["triggerPrice"] = 109
        db.add(
            ContractExecution(
                id=str(n),
                period_id=1,
                environment="paper",
                symbol=symbol,
                action="STOP" if n == 4 else "MARKET",
                status="FILLED",
                payload=command,
                created_at=at,
                updated_at=at,
            )
        )
        db.add(
            PaperExchangeRecord(
                kind="trade",
                symbol=symbol,
                exchange_id=str(n),
                timestamp=stamp(n),
                payload=dict(
                    orderId=n,
                    side=side,
                    price=price,
                    qty=qty,
                    commissionAsset="USDT",
                    commission=qty,
                    realizedPnl=100 - price,
                ),
            )
        )
    for kind in ("TRANSFER", "FUNDING_FEE"):
        db.add(
            PaperExchangeRecord(
                kind="income",
                symbol=symbol,
                exchange_id=kind,
                timestamp=stamp(2),
                payload=dict(incomeType=kind, asset="USDT", income=2 if kind == "FUNDING_FEE" else 10000),
            )
        )
    db.add(
        PaperAccountSnapshot(
            observed_at=start + timedelta(hours=2),
            payload={
                "synced_at": (start + timedelta(hours=2)).isoformat(),
                "marks": {symbol: "80"},
                "account": {"totalMarginBalance": "90000"},
            },
        )
    )
    if external:
        db.add(
            PaperExchangeRecord(
                kind="trade",
                symbol=symbol,
                exchange_id="999",
                timestamp=stamp(2),
                payload=dict(orderId=999, side="SELL", price=100, qty=1),
            )
        )
    db.flush()


def paper(db):
    return service.report(
        db, market="contract", key=key, environment="paper", start=start + timedelta(hours=2), end=end, admin=True
    )


def test_short_partial_carry_stop_and_transfer(db):
    seed(db)
    r = paper(db)["reports"][0]
    assert (r["period"], r["mode"], r["version"]) == (1, "flexible", RESEARCH_ROUND)
    assert (r["count"], r["fee"], r["funding"], r["slippage"], r["pnl"]) == (2, 4, -2, 4, -2)
    assert r["trades"][0]["exit_reason"] == "保护止损"
    assert r["trades"][1]["pnl"] == 9 and r["trades"][0]["mfe"] == 0.2
    assert r["rate"] == -0.002 and r["trades"][0]["leverage"] == 4


def test_external_addition_does_not_erase_strategy_fills(db):
    seed(db, True)
    report, = paper(db)["reports"]
    assert report["count"] == 2
    assert report["pnl"] == -2


def test_manual_exit_is_included_without_reduce_command_and_uses_entry_equity(db):
    seed(db)
    opening = db.get(ContractExecution, "1")
    opening.payload = {**opening.payload, "equity": "2000"}
    for key in ("3", "4"):
        db.delete(db.get(ContractExecution, key))
    db.flush()
    report, = paper(db)["reports"]
    assert report["count"] == 2 and report["pnl"] == -2
    assert report["rate"] == -0.001
    assert report["trades"][1]["rate"] == 9 / 2000
    assert report["curve"][-1]["nav"] == 0.999
    assert report["trades"][0]["exit_reason"] == "手动平仓"


def test_simulation_and_pre_entry_benchmark(db):
    db.add(SimulationAccount(strategy=key, started=stamp(0), evaluated=stamp(24), status="OK", realized=100))
    db.add(
        SimulationTrade(
            strategy=key,
            symbol=symbol,
            opened=stamp(1),
            closed=stamp(4),
            quantity=1,
            entry=100,
            exit=101,
            profit=0.96,
            stage=1,
            profile={"exit_fee": "0.04"},
            performance={"version": "V", "mfe": 0.05, "mae": -0.01},
        )
    )
    db.add(SimulationFunding(strategy=key, symbol=symbol, timestamp=stamp(2), quantity=1, cost=0.2))
    db.merge(FuturesContract(symbol=symbol, category="crypto"))
    for day in range(-21, 1):
        db.add(
            FuturesDailyBar(
                symbol=symbol,
                timestamp=stamp(day * 24),
                close=100 + day if day < 0 else 10,
                open=100,
                high=110,
                low=5,
                turnover=0,
                volume=0,
            )
        )
    r = service.report(db, market="contract", key=key, environment="simulation", start=start, end=end)["reports"][0]
    assert r["pnl"] == pytest.approx(0.72)
    assert r["trades"][0]["regime"] == "上涨" and r["mae"] == -0.01


@pytest.mark.parametrize("market", ["CN", "US"])
def test_stock_cross_window_adjustment(db, market):
    spec = next(s for s in ACTIVE_STRATEGIES if market in s.markets)
    code = "000001.SZ" if market == "CN" else "TEST.US"
    for i, action in enumerate(["BUY", "SELL"]):
        fill = dict(
            code=code,
            name="测试证券",
            action=action,
            price=100 if not i else 55,
            quantity=1 + i,
            pnl=10 * i,
            reasons=["规则"],
        )
        # Same key, separate historical account. Only the reviewed version belongs in performance.
        for version in ("1", "2"):
            db.add(
                StockStrategyDay(
                    strategy_key=spec.key,
                    market=market,
                    version=version,
                    trade_date=start.date() + timedelta(days=5 * i),
                    nav=100,
                    daily_return=0,
                    total_return=0,
                    drawdown=0,
                    max_drawdown=0,
                    exposure=0,
                    payload={"fills": [fill]},
                )
            )
    r = service.report(db, market=market, key=spec.key, environment="simulation", start=start + timedelta(days=1), end=end)
    assert [row["version"] for row in r["reports"]] == [spec.version]
    t = r["reports"][0]["trades"][0]
    assert t["entry"] == 50 and t["pnl"] == 10 and t["name"] == "测试证券"


def test_options_estimated_and_no_equity(db):
    for n in range(2):
        db.add(
            IntradaySimulationTrade(
                id=str(n),
                symbol="ALT.US" if n else "TEST.US",
                trading_date=start.date(),
                process_id=str(n),
                status="closed",
                payload=dict(
                    entry_at=start.isoformat(),
                    exit_at=(start + timedelta(hours=1)).isoformat(),
                    side=-1,
                    entry_price=10,
                    exit_price=9,
                    peak_gain=1.5,
                    trough_gain=-0.5,
                    estimated=bool(n),
                ),
            )
        )
    r = service.report(db, market="options", key="intraday", start=start, end=end)
    s = r["reports"][0]
    assert s["rate"] is None and s["count"] == 1 and s["pnl"] == 1 and r["warnings"]
    assert s["trades"][0]["name"] == "名称暂缺" and s["mae"] == -0.05


def test_public_api_never_queries_admin_tables(db):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/performance")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(role="user")
    client = TestClient(app)
    path = "/api/v1/performance"
    params = dict(market="contract", key=key, start=start.isoformat(), end=end.isoformat())
    assert client.get(path + "/strategies").json()[0]["key"] == "perp_gk_exp_ccgk_early_8h_1x"
    for env in ("paper", "live"):
        assert client.get(path, params={**params, "environment": env}).status_code == 403
    assert client.get(path, params={**params, "start": "2026-01-01"}).status_code == 422
    response = client.get(path, params=params)
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json()["environments"] == ["simulation", "backtest"]
    assert len(response.json()["reports"]) == 2


@pytest.mark.parametrize("partial", [True, False])
def test_stop_filled_after_report_end_does_not_erase_prior_realized_pnl(db, partial):
    seed(db)
    stop = db.get(ContractExecution, "4")
    stop.created_at = start + timedelta(hours=3, minutes=5)
    if partial:
        match = db.get(PaperExchangeRecord, ("trade", symbol, "4"))
        match.payload = {**match.payload, "qty": 0.5, "commission": 0.5}
        db.add(PaperExchangeRecord(kind="trade", symbol=symbol, exchange_id="44", timestamp=stamp(3.25),
                                   payload=match.payload))
    # Unrelated trades after the cutoff must not affect reconciliation.
    db.add(PaperExchangeRecord(kind="trade", symbol=symbol, exchange_id="55", timestamp=stamp(3.75),
                               payload={"orderId": 55, "price": 100, "qty": 1, "side": "BUY"}))
    db.flush()
    for cutoff in (timedelta(hours=3, minutes=30), timedelta(hours=4)):
        if cutoff == timedelta(hours=4):
            db.delete(db.get(PaperExchangeRecord, ("trade", symbol, "55")))
        result = service.report(db, market="contract", key=key, environment="paper", start=start,
                                end=start + cutoff, admin=True)
        assert not result["warnings"]
        report, = result["reports"]
        assert report["count"] == 1 and report["pnl"] == 9
    assert paper(db)["reports"][0]["count"] == 2
    # Absence of a linked fill remains a real reconciliation failure.
    db.delete(db.get(PaperExchangeRecord, ("trade", symbol, "4")))
    missing = service.report(db, market="contract", key=key, environment="paper", start=start,
                             end=start + timedelta(hours=3, minutes=30), admin=True)
    assert missing["warnings"] and not missing["reports"]


def test_manual_exit_split_across_cutoff_is_only_counted_at_its_last_fill(db):
    seed(db)
    for key_id in ("3", "4"):
        db.delete(db.get(ContractExecution, key_id))
    second = db.get(PaperExchangeRecord, ("trade", symbol, "4"))
    second.payload = {**second.payload, "orderId": 3}

    def reports(first, last):
        result = service.report(db, market="contract", key=key, environment="paper", admin=True,
                                start=start + timedelta(hours=first), end=start + timedelta(hours=last))
        assert not result["warnings"]
        return [(r["count"], r["pnl"]) for r in result["reports"]]

    assert reports(2, 3.5) == []
    assert reports(3.5, 5) == reports(2, 5) == [(1, -2)]


def test_spanning_order_cannot_use_fills_from_another_strategy_period(db):
    seed(db)
    db.get(ContractExecution, "4").created_at = start + timedelta(hours=3, minutes=5)
    db.get(CryptoStrategyPeriod, 1).ended_at = start + timedelta(hours=4)
    result = service.report(db, market="contract", key=key, environment="paper", start=start,
                            end=start + timedelta(hours=3, minutes=30), admin=True)
    assert result["warnings"] and not result["reports"]


def test_exchange_split_fills_and_millisecond_checkpoint(db):
    seed(db)
    db.add(PaperAccountSnapshot(observed_at=start + timedelta(minutes=15), payload={"flat_since_sync": stamp(0.25)}))
    close = db.get(PaperExchangeRecord, ("trade", symbol, "3"))
    close.payload = {**close.payload, "qty": 0.5, "commission": 0.5, "realizedPnl": 5}
    db.add(
        PaperExchangeRecord(
            kind="trade",
            symbol=symbol,
            exchange_id="33",
            timestamp=stamp(3.1),
            payload={**close.payload, "price": 94, "realizedPnl": 3},
        )
    )
    r = paper(db)["reports"][0]
    assert r["count"] == 2 and r["trades"][1]["exit"] == 92
    assert r["pnl"] == -4 and r["fee"] == 4 and r["funding"] == -2


def test_mismatched_command_or_missing_commission_excluded(db):
    seed(db)
    command = db.get(ContractExecution, "1")
    command.payload = {**command.payload, "strategy": "other"}
    assert not paper(db)["reports"]
    command.payload = {**command.payload, "strategy": key}
    opening = db.get(PaperExchangeRecord, ("trade", symbol, "1"))
    opening.payload = {**opening.payload, "commissionAsset": "BNB"}
    assert not paper(db)["reports"]


def test_capture_handles_tiny_favorable_excursions():
    a = Trade(symbol, start, start, 1, 100, 90, -10, mfe=0.0001)
    b = Trade(symbol, start, start, 1, 100, 120, 20, mfe=0.25)
    r = calculate([a, b], 100, start, end)
    assert r["capture"] == pytest.approx(0.1 / 0.2501)
    assert r["max_drawdown"] == 0


def test_stale_simulation_stops_at_last_observation(db):
    db.add(SimulationAccount(strategy=key, started=stamp(0), evaluated=stamp(4), status="OK", realized=1))
    db.add(
        SimulationTrade(
            strategy=key,
            symbol=symbol,
            opened=stamp(1),
            closed=stamp(4),
            quantity=1,
            entry=100,
            exit=101,
            profit=1,
            stage=1,
            profile={"peak_price": "104", "peak_bar": stamp(3)},
        )
    )
    r = service.report(db, market="contract", key=key, environment="simulation", start=start, end=end)["reports"][0]
    assert r["mfe"] == pytest.approx(0.04) and r["mae"] is None
    assert r["cagr"] is None and r["version"] == "未知"
    assert r["end"] == start + timedelta(hours=4, milliseconds=1)


def test_exchange_missing_opening_equity_never_uses_transfer_contaminated_period_base(db):
    seed(db)
    opening = db.get(ContractExecution, "1")
    opening.payload = {k: v for k, v in opening.payload.items() if k != "equity"}
    result = paper(db)
    assert result["warnings"] and not result["reports"]


def test_current_performance_roster_excludes_unreviewed_versions(db):
    assert {(item["market"], item["key"]) for item in service.catalog()} == {
        ("US", "us_sp500_idio_beta_s4"), ("CN", "cn_allmarket_p60_n5"), ("options", "intraday"),
        ("contract", "perp_gk_exp_ccgk_early_8h_1x"), ("contract", "tradfi_trend_recovery_4h_1x"),
        ("contract", "perp_macro_squeeze_8h_1x"), ("contract", "perp_vchan_semivol_8h_1x"),
        ("contract", "perp_crypto5_ofi_carry_12h_1x"), ("contract", "perp_lead15_xs_rv_24h_1x"),
        ("contract", "soxl_sqbox_3h_s2_1x"),
        ("CN", "cn_dual20_s2_tilt65"), ("CN", "cn_capitulation_mr_s2"), ("CN", "cn_mainboard10_lowvol_s2"),
        ("US", "us_ndx_amihud_idio_s4"), ("US", "us_non_ndx_gap_drift_s3"), ("US", "us_non_ndx_pullback_barbell_s5"),
    }
    for market, inactive in (("US", "breadth"), ("CN", "hybrid_score60"), ("contract", "retired")):
        with pytest.raises(ValueError, match="策略或市场不存在"):
            service.report(db, market=market, key=inactive, start=start, end=end)


@pytest.mark.parametrize("market", ["CN", "US", "contract"])
def test_backtest_profiles_and_range_api(db, market):
    from zoneinfo import ZoneInfo

    app = FastAPI()
    app.include_router(router, prefix="/performance")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_current_user] = lambda: SimpleNamespace(role="user")
    client = TestClient(app)
    catalog = client.get("/performance/strategies").json()
    specs = [s for s in catalog if s["market"] == market]
    assert len(specs) == (7 if market == "contract" else 4)
    assert all(s["backtest_range"] is None for s in catalog if s["market"] == "options")
    since, until, base = backtest.window(market)
    assert since.tzinfo == until.tzinfo == UTC
    for spec in specs:
        assert spec["core_factors"] == [f["key"] for f in spec["factors"]]
        assert spec["research_id"] and spec["research"]["maxdd_pct"] < 0
        if market != "CN":
            assert spec["research"]["long_maxdd_pct"] < 0
        assert spec["factors"] and all(f["market"] == ("PERP" if market == "contract" else market)
                                       for f in spec["factors"])
        assert spec["backtest_range"] == backtest.range_dates(market)
        params = dict(market=market, key=spec["key"], start=since.isoformat(), end=until.isoformat(),
                      environment="backtest")
        response = client.get("/performance", params=params)
        assert response.status_code == 200
        reports = response.json()["reports"]
        assert len(reports) == (2 if market == "contract" else 1)
        for report in reports:
            assert report["base"] == base
            if market != "contract":
                # Closed-trade reports can differ from marked NAV when final holdings remain open.
                closed = {"C2_P3_03": (493, .843994569), "C1_11": (127, .358826194),
                          "P3S_04": (112, .425028554), "P2R_08": (511, .436027748)}
                if spec["research_id"] in closed:
                    count, rate = closed[spec["research_id"]]
                    assert report["count"] == count and report["cagr"] == pytest.approx(rate)
                else:
                    assert report["cagr"] > .50
            buckets = [g for g in report["groups"] if g["dimension"] == "factor_bucket"]
            assert sum(g["count"] for g in buckets) == report["count"]
            assert sum(g["pnl"] for g in buckets) == pytest.approx(report["pnl"])
            for trade in report["trades"]:
                assert trade["entry_score"] is not None and trade["factor_bucket"] != "未知"
                if market != "contract":
                    assert trade["name"]
                    for column in ("opened", "closed"):
                        stamp = datetime.fromisoformat(trade[column]).astimezone(ZoneInfo(service.ZONES[market]))
                        assert (stamp.hour, stamp.minute) == (9, 30)
    params.update(start=(until-timedelta(days=1830)).isoformat())
    assert client.get("/performance", params=params).status_code == 200
    assert client.get("/performance", params={**params, "environment":"simulation"}).status_code == 422
    assert client.get("/performance", params={**params, "start":(until-timedelta(days=1831)).isoformat()}).status_code == 422


def test_full_nav_receipts_and_legacy_archive():
    expected = {
        "H1_p5_b35_f1_B": (112.02, -19.71),
        "C2_P3_03": (82.11, -20.10),
        "C1_11": (35.91, -17.61),
        "CN1_v2_br40": (72.56, -12.72),
        "M2": (116.43, -24.07),
        "T1": (103.00, -23.55),
        "P3S_04": (42.54, -23.82),
        "P2R_08": (43.42, -19.93),
        "AD402": (704.94, -29.31),
        "PERP2_TradFi_v3_T11_g28_b33": (679.54, -23.83),
        "M01": (601.65, -27.10),
        "Y107": (558.33, -26.93),
        "P6A06": (249.62, -29.23),
        "S4B05": (199.92, -29.32),
        "PERP5_SOXL_SqBox3h_S2": (4065.22, -47.87),
    }
    items = [s for s in service.catalog() if s["market"] != "options"]
    assert {s["research_id"] for s in items} == set(expected)
    for item in items:
        r = item["research"]
        assert (r["cagr_pct"], r["maxdd_pct"]) == pytest.approx(expected[item["research_id"]], abs=.005)
        if item["market"] == "contract":
            assert r["liquidations"] == r["long_liquidations"] == 0
            assert CATALOG[item["key"]]["research"]["core_factors"] == item["core_factors"]
    for market, key in [("contract", DUAL_ALPHA_BETA), ("CN", "cn_largecap_s2_150m"), ("US", "regression_dd20")]:
        assert backtest.ledger_version(market, key) == "2026-12-22-high-cagr-factors"
        assert backtest.ledger(market, key, "fixed")
