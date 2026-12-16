"""Bound preview working sets without dropping option-chain evidence."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock
from weakref import ref

import pytest
from sqlalchemy import event

from finance_analysis.integrations.options.models import OptionChain
from finance_analysis.market_review.trading_calendar import get_completed_trading_days
from finance_analysis.options_intelligence.preview_cache import load_preview
from finance_analysis.options_intelligence.service import OptionsIntelligenceService
from tests.preview_database import preview_repository

from .test_repository import save


def test_preview_releases_each_chain_after_one_checkpoint(repository, now, config):
    class Contracts(list):
        pass

    now = now.replace(hour=18)
    symbols = ["AAA.US", "BBB.US", "CCC.US"]
    repository.monitored_symbols = lambda: symbols
    cache = preview_repository()
    market = Mock()
    market.get_daily_bars.return_value = SimpleNamespace(data={})
    engine = OptionsIntelligenceService(repository, market, config, preview_repository=cache)
    previous = []
    writes = []
    publish = cache.publish

    def record(*args, **kwargs):
        writes.append([row["item_key"] for row in args[4]])
        return publish(*args, **kwargs)

    def compute(symbol, *args, **kwargs):
        assert all(pointer() is None for pointer in previous)
        if symbol == "BBB.US":
            raise ValueError("unavailable")
        contracts = Contracts([{"symbol": symbol, "data": "x" * 4096}])
        previous.append(ref(contracts))
        return {"symbol": symbol, "status": "ready", "contracts": contracts, "events": []}

    cache.publish = record
    engine.run = compute
    result = engine.scan(now=now, view="preview")
    assert writes == [[], ["AAA.US"], [], ["CCC.US"]]
    assert all(pointer() is None for pointer in previous)
    assert result["status_counts"] == {"success": 2, "failed": 1, "unfinished": 0}
    assert all("contracts" not in row for row in result["results"])
    summary = load_preview(repository=cache, now=now)
    assert summary["failures"] == [{"status": "failed", "reason": "unavailable", "symbol": "BBB.US"}]
    for code in ("AAA.US", "CCC.US"):
        detail = load_preview(repository=cache, now=now, symbol=code)
        assert detail["contracts"] == [{"symbol": code, "data": "x" * 4096}]
    sessions = get_completed_trading_days("us", 21, now)
    assert market.get_daily_bars.call_args.args == (symbols, sessions[0], sessions[-1])


def test_intraday_volatility_history_uses_only_prior_daily_projections(repository, observation, now, config):
    before = now.date()
    prior = now - timedelta(days=1)
    save(repository, observation, prior, config, iv_30d=0.21, iv_source=["alpaca", "opra"])
    save(repository, observation, prior + timedelta(minutes=30), config, iv_30d=0.42)
    save(repository, observation, now, config, iv_30d=0.8)
    save(repository, observation, prior - timedelta(days=7), config, iv_30d=0.1)
    statements = []
    with repository.db.get_session() as session:
        event.listen(session.get_bind(), "before_cursor_execute", lambda c, cur, sql, *args: statements.append(sql))
    history = repository.preview_history("AAPL.US", before, 7)
    assert len(statements) == 1 and "option_quote_snapshot" not in statements[0]
    assert len(history) == 1 and history[0]["trade_date"] == prior.date()
    assert history[0]["mode"] == "daily" and "rows" not in history[0]
    metrics = history[0]["metrics"]
    assert metrics["iv_30d"] == 0.21 and metrics["iv_source"] == ["alpaca", "opra"]
    assert not ({"events", "contracts", "coverage"} & metrics.keys())


@pytest.mark.parametrize("previous_oi", [None, 0, 120])
def test_oi_lookup_keeps_newest_exact_feed_and_date_even_if_null(repository, observation, now, config, previous_oi):
    oi_date = now.date() - timedelta(days=2)
    first = observation.model_copy(update={"oi_date": oi_date, "open_interest": 50})
    save(repository, first, now - timedelta(days=3), config)
    latest = first.model_copy(update={"open_interest": previous_oi})
    save(repository, latest, now - timedelta(days=1), config)
    save(repository, first, now, config)
    key = (first.symbol, "alpaca", "opra", oi_date)
    found = repository.prior_open_interest("AAPL.US", now.date(), {key})
    assert list(found) == [key] and found[key].open_interest == previous_oi
    assert not repository.prior_open_interest("AAPL.US", now.date(), {(first.symbol, "alpaca", "indicative", oi_date)})
    assert not repository.prior_open_interest("AAPL.US", now.date() + timedelta(days=8), {key})
    current = first.model_copy(update={"oi_date": now.date() - timedelta(days=1), "open_interest": 150})
    chain = OptionChain(symbol="AAPL.US", observed_at=now, observations=[current])
    engine = OptionsIntelligenceService(repository, Mock(), config)
    changes = engine._oi_changes(chain, now.date(), now)
    if previous_oi is None:
        assert not changes
    else:
        assert changes[key[:3]]["change"] == 150 - previous_oi


def test_undated_oi_skips_history_chains(repository, observation, now, config):
    market = Mock()
    market.get_option_chain.return_value = OptionChain(symbol="AAPL.US", observed_at=now, observations=[observation])
    market.get_daily_bars.return_value = SimpleNamespace(data={})
    repository.history = Mock(side_effect=AssertionError("preview should not load historical chains"))
    repository.prior_open_interest = Mock(side_effect=AssertionError("no dated OI"))
    engine = OptionsIntelligenceService(repository, market, config)
    result = engine.run("AAPL.US", now.replace(hour=18), view="preview", publish_preview=False)
    assert result["volume_history_days"] == 0 and result["contracts"][0]["oi_change"] is None
