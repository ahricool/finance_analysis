"""Public membership changes independently of yesterday's plan and price availability."""

from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from finance_analysis.database.repositories.universe import UniverseResolver
from finance_analysis.integrations.market_data.models import BatchBarResult
from finance_analysis.stock_strategies.custom_prices import custom_prices
from finance_analysis.stock_strategies.features import DataNotReady
from finance_analysis.stock_strategies.inputs import InputLoader
from finance_analysis.stock_strategies.service import StockStrategyService, custom_instruments
from .test_cn_raw import A, B, MAIN, ETFS, BENCH, DAY, DUAL, ALL, Bars
from .test_inputs import Repository, universe
from .test_service_api import lock


def member(code, kind="STOCK", status="ACTIVE"):
    return SimpleNamespace(code=code, name=code, instrument_type=kind, listing_status=status,
                           market="US" if code.endswith(".US") else "CN")


def resolver(pools):
    def group(key):
        kind = "STRATEGY" if key.endswith(("_daily_sync", "_index_etf")) else "INDEX"
        return SimpleNamespace(key=key, id=key, enabled=True, universe_type=kind)

    return UniverseResolver(SimpleNamespace(
        get_by_key=group,
        list_included_universes=lambda key: [group(k) for k in pools if k != key] if key.endswith("daily_sync") else [],
        list_members=lambda key: [SimpleNamespace(instrument=r, updated_at=None) for r in pools[key]],
    ))


def test_daily_sync_replaces_old_launch_and_only_prior_plan_can_buy_removed_stock(repository):
    funds = [member(code, "ETF") for code in ETFS]
    pools = {
        "cn_daily_sync": [member(BENCH, "ETF")],
        "cn_csi2000": [member(A), member(B)],
        "cn_index_etf": funds,
        "cn_csi300": [member(MAIN)],
        "cn_csi500": [],
    }
    loader = InputLoader(repository=Bars(), resolver=resolver(pools))
    service = StockStrategyService(repository, loader, (DUAL, ALL), lock)

    def run(day, key=None):
        return service.run("CN", key, now=datetime(2026, 12, day, 12, tzinfo=timezone.utc))

    assert run(15)["success"] == 2
    first = service.detail(DUAL.key, "CN")
    assert first["latest"]["payload"]["plan"]["candidates"][0]["code"] == A
    pools["cn_csi2000"][0] = member("600003.SH")
    assert run(16, DUAL.key)["success"] == 1
    second = service.detail(DUAL.key, "CN")
    assert second["universe"]["stocks"] == sorted([B, MAIN, "600003.SH"])
    assert second["universe"]["hash"] != first["universe"]["hash"]
    payload = second["latest"]["payload"]
    assert payload["provenance"]["universe_hash"] == second["universe"]["hash"]
    assert payload["provenance"]["coverage"] == 1
    assert A in payload["positions"]
    assert A not in [r["code"] for r in payload["plan"]["candidates"]]
    pools["cn_csi2000"][0] = member("600004.SH")
    assert run(16, ALL.key)["success"] == 1
    assert service.detail(ALL.key, "CN")["universe"] == second["universe"]
    assert run(17)["success"] == 2
    assert "600004.SH" in service.detail(ALL.key, "CN")["universe"]["stocks"]
    assert repository.last_universe("CN", DAY, first["universe"])[1] == first["universe"]


def test_us_sync_filters_types_and_retains_index_screens():
    a, b, outside = member("A.US"), member("B.US"), member("C.US", status="DELISTED")
    fund = member("QQQ.US", "ETF")
    pools = {
        "us_daily_sync": [member("SOXX.US"), member("SPY.US", "ETF"), member("VIX.US", "INDEX"),
                          member("D.US", status="DELISTED"), member(A)],
        "us_index_etf": [fund, member("XLE.US")],
        "us_sp500": [a, outside],
        "us_nasdaq100": [b, outside],
    }
    loader = InputLoader(repository=Repository(), resolver=resolver(pools))
    scope = loader.freeze("US")
    assert scope["stocks"] == ["A.US", "B.US"]
    assert scope["breadth"] == ["A.US"]
    assert scope["nasdaq100"] == ["B.US"]
    assert scope["etfs"] == ["QQQ.US"]
    assert "C.US" not in scope["instruments"]


def test_dropped_positions_and_candidates_do_not_modify_membership():
    state = dict(positions={"X.US": dict(name="旧仓"), "A.US": {}},
                 plan=dict(candidates=[dict(code="Y.US", name="候选", leg="park")]))
    assert custom_instruments(DUAL, state, universe()) == {
        "X.US": dict(name="旧仓", type="STOCK"), "Y.US": dict(name="候选", type="ETF")
    }


def test_custom_fetch_only_missing_and_never_patch_public_suspensions():
    class Gaps(Repository):
        def daily_groups(self, codes, start, end):
            for code, rows in super().daily_groups(codes, start, end):
                if code != "Y.US":
                    yield code, rows[:-1] if code in ("X.US", "B.US") else rows

    scope = universe()
    scope["custom"] = {code: dict(type="STOCK", name=code) for code in ("X.US", "Y.US", "Z.US")}
    service = Mock()
    day = date(2026, 10, 19)

    def remote(codes, start, end, **options):
        assert codes == ["X.US", "Y.US"] and end == day
        assert options == {"adjustment": "forward", "source_policy": "remote_only"}
        return BatchBarResult(data={
            c: [SimpleNamespace(trade_date=r["date"], open=20, high=21, low=19, close=20, volume=100, amount=None)
                for r in rows] for c, rows in Repository().daily_groups(codes, start, end)
        })

    service.get_daily_bars.side_effect = remote
    loader = InputLoader(repository=Gaps(), resolver=SimpleNamespace(), market_data=service)
    with pytest.raises(DataNotReady, match="50.0%"):
        loader.load_daily("US", day, scope, raw_db=False)
    scope["stocks"] = ["A.US"]
    data = loader.load_daily("US", day, scope, raw_db=False)
    assert data.stocks == ("A.US",)
    assert data.features["X.US"]["previous_close"] == 20
    assert data.features["Y.US"]["valid"]
    assert data.provenance["custom_price_sources"] == {"X.US": "remote", "Y.US": "remote"}
    assert service.get_daily_bars.call_count == 2


def test_custom_prices_do_not_mix_adjustments_or_fabricate_suspended_days():
    service = Mock()
    sessions = [date(2026, 12, 14), DAY]
    old = {A: [dict(date=sessions[0], close=100)]}
    service.get_daily_bars.return_value = BatchBarResult(data={A: [SimpleNamespace(trade_date=DAY)]})
    custom = {A: dict(name="测试")}
    assert "窗口不完整" in custom_prices(custom, old, sessions, service)[1][A]
    service.get_daily_bars.return_value = BatchBarResult(request_errors={A: "timeout"})
    assert "请求失败" in custom_prices(custom, old, sessions, service)[1][A]
    service.get_daily_bars.return_value = BatchBarResult(missing_symbols=[A])
    assert custom_prices(custom, old, sessions, service) == ({}, {})
    assert old[A] == [dict(date=sessions[0], close=100)]


def test_custom_price_failure_only_blocks_dependent_strategy(repository):
    from finance_analysis.stock_strategies.registry import ACTIVE_STRATEGIES
    from finance_analysis.stock_strategies.evolution import MACRO
    from finance_analysis.stock_strategies.orthogonal import PB

    class Gaps(Repository):
        def daily_groups(self, codes, start, end):
            for code, rows in super().daily_groups(codes, start, end):
                if code != "XLE.US":
                    yield code, rows

    provider = Mock()
    provider.get_daily_bars.return_value = BatchBarResult(request_errors={"XLE.US": "timeout"})
    loader = InputLoader(repository=Gaps(), resolver=SimpleNamespace(), market_data=provider)
    loader.freeze = lambda market: dict(universe(), nasdaq100=["B.US"])
    service = StockStrategyService(repository, loader, lock_factory=lock)
    result = service.run("US", now=datetime(2026, 12, 29, 4, tzinfo=timezone.utc))
    assert provider.get_daily_bars.call_args.args[0] == ["XLE.US"]
    assert result["success"] == 3 and result["waiting"] == 1, result
    spec = next(s for s in ACTIVE_STRATEGIES if s.family == PB)
    assert set(custom_instruments(spec, {"positions": {}}, universe())) == set(MACRO)
    assert "XLE.US" in repository.latest(spec, "US")[1]["reason"]


def test_catch_up_never_applies_later_membership_to_an_earlier_session(repository):
    from .test_cn_raw import raw_loader

    loader = raw_loader()
    original = loader.freeze("CN")
    service = StockStrategyService(repository, loader, (DUAL,), lock)
    assert service.run("CN", now=datetime(2026, 12, 15, 12, tzinfo=timezone.utc))["success"] == 1
    loader.freeze = lambda market: dict(original, hash="next", observed_date="2026-12-17")
    assert service.run("CN", now=datetime(2026, 12, 17, 12, tzinfo=timezone.utc))["success"] == 2
    assert repository.last_universe("CN", date(2026, 12, 16), original)[1]["hash"] == original["hash"]
    assert repository.last_universe("CN", date(2026, 12, 17), original)[1]["hash"] == "next"


def test_remote_custom_window_rebases_suspended_position_with_matching_old_anchor():
    day, anchor = date(2026, 10, 19), date(2024, 1, 2)
    scope = universe()
    scope["custom"] = {"X.US": dict(name="旧仓", type="STOCK")}
    scope["custom_anchors"] = {"X.US": {anchor.isoformat()}}

    class Gaps(Repository):
        def daily_groups(self, codes, start, end):
            yield from super().daily_groups([code for code in codes if code != "X.US"], start, end)

    repo = Gaps()
    provider = Mock()
    provider.get_daily_bars.return_value = BatchBarResult(data={"X.US": [
        SimpleNamespace(trade_date=d, open=20, high=21, low=19, close=20, volume=100, amount=None)
        for d in (anchor, day)
    ]})
    loader = InputLoader(repository=repo, resolver=SimpleNamespace(), market_data=provider)
    data = loader.load_daily("US", day, scope, anchor_dates=[anchor.isoformat()], raw_db=False)
    assert provider.get_daily_bars.call_args.args == (["X.US"], anchor, day)
    assert "X.US" in repo.anchor_request[0]
    assert data.prices["X.US"][anchor.isoformat()] == 20
    assert data.features["X.US"]["history_count"] == 1


def test_macro_overlap_cannot_bypass_public_etf_coverage():
    from finance_analysis.stock_strategies.evolution import BARBELL

    class MissingPublicETF(Repository):
        def daily_groups(self, codes, start, end):
            for code, rows in super().daily_groups(codes, start, end):
                yield code, rows[:-1] if code == "XLP.US" else rows

    provider = Mock()
    loader = InputLoader(repository=MissingPublicETF(), resolver=SimpleNamespace(), market_data=provider)
    scope = dict(universe(), etfs=["XLP.US"])
    scope["custom"] = custom_instruments(SimpleNamespace(family=BARBELL), {"positions": {}}, scope)
    with pytest.raises(DataNotReady, match="ETF收盘覆盖"):
        loader.load_daily("US", date(2026, 10, 19), scope, raw_db=True)
    provider.get_daily_bars.assert_not_called()


def test_old_missing_mark_is_recovered_even_when_recent_custom_history_is_complete():
    day, old = date(2026, 10, 19), date(2024, 1, 2)
    scope = dict(universe(), custom={"X.US": dict(name="旧仓", type="STOCK")}, custom_anchors={"X.US": {old.isoformat()}})
    provider = Mock()

    def remote(codes, start, end, **options):
        return BatchBarResult(data={
            c: [SimpleNamespace(trade_date=r["date"], open=20, high=21, low=19, close=20, volume=100, amount=None)
                for r in rows] for c, rows in Repository().daily_groups(codes, start, end)
        })

    provider.get_daily_bars.side_effect = remote
    loader = InputLoader(repository=Repository(), resolver=SimpleNamespace(), market_data=provider)
    data = loader.load_daily("US", day, scope, anchor_dates=[old.isoformat()], raw_db=False)
    assert data.prices["X.US"][old.isoformat()] == 20
    assert data.features["X.US"]["close"] == 20
    assert data.prices["A.US"][old.isoformat()] == 123


def test_retry_after_index_refresh_remembers_pool_even_if_every_account_waited(repository):
    from .test_cn_raw import raw_loader

    loader = raw_loader()
    original = loader.freeze("CN")
    service = StockStrategyService(repository, loader, (DUAL, ALL), lock)
    friday = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)
    # One day settled before a membership change, followed by a day without any successful snapshot.
    assert service.run("CN", now=friday.replace(day=17))["success"] == 2
    loader.freeze = lambda market: dict(original, hash="friday", observed_date="2026-12-18")
    load = loader.load
    loader.load = Mock(side_effect=DataNotReady("upstream delayed"))
    assert service.run("CN", now=friday)["waiting"] == 2
    loader.load = load
    loader.freeze = lambda market: dict(original, hash="sunday", observed_date="2026-12-20")
    assert service.run("CN", now=friday.replace(day=21))["success"] == 4
    assert repository.last_universe("CN", friday.date(), original)[1]["hash"] == "friday"
    assert service.detail(DUAL.key, "CN")["universe"]["hash"] == "sunday"
