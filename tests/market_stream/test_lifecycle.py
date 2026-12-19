from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from finance_analysis.integrations.market_data.realtime_state import keys
from finance_analysis.integrations.market_data.realtime_state.models import QuoteState
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.market_stream.config import MarketStreamConfig
from finance_analysis.market_stream.leader_lock import LeaderLock
from finance_analysis.market_stream.service import MarketStreamService
from finance_analysis.market_stream.symbol_state import SubscriptionTarget, SymbolRuntimeState, SymbolStatus
from finance_analysis.market_stream.watchlist_monitor import WatchListMonitor
from tests.market_stream.fakes import FakeRedis, FakeStreamingClient, wait_until


@pytest.mark.asyncio
async def test_leader_lock_prevents_second_instance_and_checks_token() -> None:
    redis = FakeRedis()
    first = LeaderLock(redis, ttl_seconds=30)
    second = LeaderLock(redis, ttl_seconds=30)
    assert await first.acquire()
    assert not await second.acquire()
    assert await first.renew()
    redis.strings[keys.LEADER_LOCK_KEY] = "another-token"
    assert not await first.renew()
    assert not await first.release()


@pytest.mark.asyncio
async def test_service_request_stop_is_graceful_and_heartbeat_has_ttl(monkeypatch) -> None:
    from unittest.mock import AsyncMock
    from finance_analysis.intraday_options import scheduler
    from finance_analysis.paper_trade import runtime as paper
    from finance_analysis.live_trade import runtime as live
    forbidden = AsyncMock(side_effect=AssertionError("Streamer must not start trading"))
    monkeypatch.setattr(scheduler, "run", forbidden)
    monkeypatch.setattr(paper, "run_paper_trade", forbidden)
    monkeypatch.setattr(live, "run_live_monitor", forbidden)
    from finance_analysis.contracts import service as contracts
    monkeypatch.setattr(contracts, 'run_collector', lambda redis, **kwargs: asyncio.sleep(3600))
    from finance_analysis.database.session import DatabaseManager
    monkeypatch.setattr(DatabaseManager, 'get_instance', lambda: None)
    FakeStreamingClient.instances.clear()
    redis = FakeRedis()
    repo = RealtimeStateRepository(redis)

    class History:
        async def fetch(self, symbol, market_type, count):
            return []

    config = MarketStreamConfig(
        redis_url="redis://fake",
        watchlist_poll_seconds=1,
        heartbeat_seconds=1,
        leader_lock_ttl_seconds=30,
        redis_flush_interval_ms=100,
        bar_limit=420,
    )
    service = MarketStreamService(
        config=config,
        repository=repo,
        watchlist_monitor=WatchListMonitor(
            lambda: {"AAPL.US": SubscriptionTarget("AAPL.US", "US")}
        ),
        client_factory=FakeStreamingClient,
        history_loader=History(),
    )
    task = asyncio.create_task(service.run())
    await wait_until(lambda: bool(FakeStreamingClient.instances))
    await wait_until(lambda: keys.STREAMER_HEARTBEAT_KEY in redis.hashes)
    assert redis.hashes[keys.STREAMER_HEARTBEAT_KEY]["lease_token"] == await redis.get(keys.LEADER_LOCK_KEY)
    service.request_stop()
    assert await asyncio.wait_for(task, timeout=1)
    assert FakeStreamingClient.instances[0].closed
    assert redis.closed
    assert await redis.ttl(keys.STREAMER_HEARTBEAT_KEY) == 30
    assert redis.hashes[keys.STREAMER_HEARTBEAT_KEY]["trading_owner"] == "trader"
    assert await redis.get(keys.LEADER_LOCK_KEY) is None
    forbidden.assert_not_called()


@pytest.mark.asyncio
async def test_heartbeat_refreshes_subscription_ttls_in_one_pipeline_for_200_symbols() -> None:
    redis = FakeRedis()
    service = MarketStreamService(
        config=MarketStreamConfig(redis_url="redis://fake", heartbeat_seconds=1),
        repository=RealtimeStateRepository(redis),
        client_factory=FakeStreamingClient,
    )
    for index in range(200):
        symbol = f"S{index}.US"
        service.manager.symbol_states[symbol] = SymbolRuntimeState(
            symbol=symbol,
            market_type="US",
            status=SymbolStatus.ACTIVE,
        )
        redis.hashes[keys.subscription_key(symbol)]["status"] = "ACTIVE"
        redis.expires[keys.subscription_key(symbol)] = 1
    before = redis.pipeline_executes
    task = asyncio.create_task(service._heartbeat())
    await asyncio.sleep(0.02)
    service.request_stop()
    await asyncio.wait_for(task, timeout=1.2)

    assert redis.pipeline_executes - before == 2
    assert all(
        redis.expires[keys.subscription_key(f"S{index}.US")] == 60
        for index in range(200)
    )


@pytest.mark.asyncio
async def test_subscription_state_persists_market_and_trading_date_with_ttl() -> None:
    redis = FakeRedis()
    service = MarketStreamService(
        config=MarketStreamConfig(redis_url="redis://fake"),
        repository=RealtimeStateRepository(redis),
        client_factory=FakeStreamingClient,
    )
    state = SymbolRuntimeState(
        symbol="600519.SH",
        market_type="CN",
        trading_date=date(2026, 6, 26),
        last_quote_trading_date=date(2026, 6, 26),
        status=SymbolStatus.ACTIVE,
    )
    await service._write_symbol_state(state)
    stored = redis.hashes[keys.subscription_key("600519.SH")]
    assert stored["market_type"] == "CN"
    assert stored["trading_date"] == "2026-06-26"
    assert stored["last_quote_trading_date"] == "2026-06-26"
    assert redis.expires[keys.subscription_key("600519.SH")] == 60


@pytest.mark.asyncio
async def test_inactive_subscription_is_not_renewed_and_expires() -> None:
    redis = FakeRedis()
    service = MarketStreamService(
        config=MarketStreamConfig(redis_url="redis://fake", heartbeat_seconds=1),
        repository=RealtimeStateRepository(redis),
        client_factory=FakeStreamingClient,
    )
    symbol = "AAPL.US"
    service.manager.symbol_states[symbol] = SymbolRuntimeState(
        symbol=symbol,
        market_type="US",
        status=SymbolStatus.INACTIVE,
    )
    redis.hashes[keys.subscription_key(symbol)]["status"] = "INACTIVE"
    redis.expires[keys.subscription_key(symbol)] = 1
    task = asyncio.create_task(service._heartbeat())
    await asyncio.sleep(0.02)
    service.request_stop()
    await asyncio.wait_for(task, timeout=1.2)
    assert redis.expires[keys.subscription_key(symbol)] == 1
    redis.advance(2)
    assert keys.subscription_key(symbol) not in redis.hashes


@pytest.mark.asyncio
async def test_redis_flush_failure_is_retried_without_stopping_service(monkeypatch) -> None:
    redis = FakeRedis()
    service = MarketStreamService(
        config=MarketStreamConfig(redis_url="redis://fake", redis_flush_interval_ms=100),
        repository=RealtimeStateRepository(redis),
        client_factory=FakeStreamingClient,
    )
    now = datetime(2026, 6, 26, 14, tzinfo=timezone.utc)
    service.pending_quotes["AAPL.US"] = QuoteState(
        symbol="AAPL.US", trading_date=now.date(), last_price=Decimal("1"), event_time=now, received_at=now
    )
    redis.fail_execute = True
    states = []

    async def observe_tick(stop_event, interval):
        assert interval == 0.1
        assert not stop_event.is_set()
        states.append((service.redis_degraded, "AAPL.US" in service.pending_quotes))
        if len(states) == 3:
            service.request_stop()
        return stop_event.is_set()

    monkeypatch.setattr("finance_analysis.market_stream.service.pause", observe_tick)
    await asyncio.wait_for(service._flush_redis(), timeout=5)
    assert states == [(False, True), (True, True), (False, False)]
    restored = await service.repository.get_quote("AAPL.US")
    assert restored is not None and restored.last_price == Decimal("1")
    assert restored.trading_date == now.date()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["command", "contention", "takeover", "disconnect"])
async def test_cache_error_isolation_requires_known_outcome_and_ownership(monkeypatch, case):
    from redis.exceptions import ResponseError, WatchError
    from finance_analysis.market_stream.leader_lock import CacheWriteError, ElectedRedis
    from tests.market_stream.fakes import FakePipeline

    redis = FakeRedis()
    service = MarketStreamService(config=MarketStreamConfig(redis_url="redis://fake"),
                                  repository=RealtimeStateRepository(redis))
    lock = service.leader_lock
    assert await lock.acquire()
    cache = ElectedRedis(lock)
    attempts = 0
    original = FakePipeline.execute

    async def fail(pipe):
        nonlocal attempts
        attempts += 1
        if case == "command":
            raise ResponseError("WRONGTYPE")
        if case == "disconnect":
            raise WatchError("Connection lost while watching")
        if case == "takeover" and attempts == 3:
            redis.strings[lock.key] = "successor"
        raise WatchError("Watched variable changed.")

    monkeypatch.setattr(FakePipeline, "execute", fail)
    safe = case in ("command", "contention")
    with pytest.raises(CacheWriteError if safe else RuntimeError):
        await cache.hset("auxiliary", "field", "value")
    assert attempts == (3 if case in ("contention", "takeover") else 1)
    assert lock.fenced == service.stop_event.is_set() == (not safe)
    monkeypatch.setattr(FakePipeline, "execute", original)
    if safe:
        assert await cache.set("other", "ok")
    else:
        with pytest.raises(RuntimeError):
            await cache.set("other", "blocked")
        assert await redis.get("other") is None
