"""Independent elected Trader: stock simulation, Demo execution, Live execution."""
from __future__ import annotations

from functools import partial
import asyncio
import logging
import os
import socket
import uuid

from finance_analysis.core.shutdown import Shutdown, pause
from finance_analysis.core.time import utc_now, utc_isoformat
from finance_analysis.integrations.market_data.realtime_state import keys
from finance_analysis.integrations.market_data.realtime_state.repository import RealtimeStateRepository
from finance_analysis.market_stream.config import MarketStreamConfig
from finance_analysis.market_stream.leader_lock import ElectedRedis, LeaderLock, service_redis
from finance_analysis.trader.market_cache import ConfirmedBarCache

logger = logging.getLogger(__name__)


class TraderService:
    def __init__(self, *, config=None, repository=None):
        self.config = config or MarketStreamConfig.from_env()
        self.repository = repository or RealtimeStateRepository(
            service_redis(self.config.redis_url), bar_limit=self.config.bar_limit, retain_session=True,
        )
        self.redis = self.repository.redis
        self.leader = LeaderLock(
            self.redis, key=keys.TRADER_LEADER_LOCK_KEY, ttl_seconds=self.config.leader_lock_ttl_seconds,
            on_failure=self._fence,
        )
        self.shutdown = Shutdown("Trader")
        self.stop_event = self.shutdown.stop
        self.instance_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.statuses = {}

    def _fence(self):
        self.shutdown.failed = True
        self.request_stop()

    @property
    def failed(self):
        return self.shutdown.failed

    def request_stop(self):
        self.shutdown.request()

    async def _pause(self, seconds):
        await pause(self.stop_event, seconds)

    async def _legacy_streamer_present(self, *, require_heartbeat=True):
        # A pre-split Streamer already owns and may execute Demo strategies.
        # Never start a second executor during a mixed-version upgrade.
        if not await self.redis.get(keys.LEADER_LOCK_KEY):
            return False
        heartbeat = await self.repository.get_heartbeat()
        if not heartbeat:
            return require_heartbeat
        return heartbeat.get("trading_owner") != "trader"

    async def _wait_compatible_streamer(self):
        warned = False
        while not self.stop_event.is_set():
            if not await self._legacy_streamer_present():
                return True
            if not warned:
                logger.warning("Waiting for legacy Streamer trading owner to stop")
                warned = True
            await self._pause(2)
        return False

    async def _renew(self):
        interval = max(1, self.config.leader_lock_ttl_seconds // 3)
        while not await pause(self.shutdown.drained, interval):
            try:
                if not await self.leader.renew(keepalive=True):
                    logger.error("Trader leader lease lost")
                    self.shutdown.failed = True
                    self.request_stop()
                    return
            except Exception:
                # Keep attempting token-checked renewal while old writes drain.
                logger.exception("Trader leader renewal failed")
                self.shutdown.failed = True
                self.request_stop()

    async def _monitor_legacy_owner(self):
        # A slow compatibility read must never stall execution lease renewal.
        interval = max(1, self.config.leader_lock_ttl_seconds // 3)
        while not await pause(self.stop_event, interval):
            try:
                if not await self._legacy_streamer_present(require_heartbeat=False):
                    continue
                logger.error("Legacy Streamer trading owner detected")
            except Exception:
                logger.exception("Trader compatibility check failed")
            self.shutdown.failed = True
            self.request_stop()

    async def _heartbeat(self):
        while not self.stop_event.is_set():
            try:
                pipe = self.redis.pipeline(transaction=True)
                pipe.hset(keys.TRADER_HEARTBEAT_KEY, mapping={
                    "instance_id": self.instance_id,
                    "status": "STARTING" if not self.statuses else (
                        "DEGRADED" if "RETRYING" in self.statuses.values() else "READY"
                    ),
                    "lease_token": self.leader.token,
                    "updated_at": utc_isoformat(utc_now()),
                    **self.statuses,
                })
                pipe.expire(keys.TRADER_HEARTBEAT_KEY, self.config.heartbeat_ttl_seconds)
                await pipe.execute()
            except Exception:
                logger.exception("Trader heartbeat write failed")
            await self._pause(self.config.heartbeat_seconds)

    async def _supervise(self, name, factory):
        while not self.stop_event.is_set():
            self.statuses[name] = "RUNNING"
            try:
                await factory()
            except asyncio.CancelledError:
                raise
            except Exception:
                if self.stop_event.is_set():
                    raise
                self.statuses[name] = "RETRYING"
                logger.exception("Trader module %s interrupted", name)
                await self._pause(5)
                continue
            # Paper/Live with missing credentials intentionally return.
            if name not in ("paper_trade", "live_monitor") and not self.stop_event.is_set():
                self.statuses[name] = "RETRYING"
                logger.warning("Trader module %s returned unexpectedly", name)
                await self._pause(5)
                continue
            self.statuses[name] = "INACTIVE"
            return

    async def _run_options(self):
        from finance_analysis.intraday_options.scheduler import run
        await run(self.repository, {}, self.stop_event, bar_source=ConfirmedBarCache(self.repository))

    async def _run_simulation(self):
        from finance_analysis.crypto_strategy.simulation import run
        await run(self.redis, self.stop_event)

    async def _fill_alerts(self, scope):
        from finance_analysis.trader.fill_alerts import dispatch
        while not self.stop_event.is_set():
            await asyncio.to_thread(dispatch, scope)
            await self._pause(5)

    async def _run_paper(self):
        from finance_analysis.paper_trade.runtime import run_paper_trade
        await run_paper_trade(self.redis, self.leader, self.stop_event)

    async def _run_live(self):
        from finance_analysis.live_trade.runtime import run_live_monitor
        await run_live_monitor(self.redis, self.leader, self.stop_event)

    async def run(self):
        from finance_analysis.database.session import DatabaseManager
        self.redis = self.repository.redis = ElectedRedis(self.leader)
        watcher = asyncio.create_task(self.shutdown.watch(), name="trader-shutdown")
        jobs = []
        renewer = None
        try:
            await asyncio.to_thread(DatabaseManager.get_instance)
            if await self._wait_compatible_streamer() and not self.stop_event.is_set():
                if await self.leader.acquire():
                    renewer = asyncio.create_task(self._renew(), name="trader-lease")
                    if not self.stop_event.is_set():
                        await self._serve(jobs)
                else:
                    logger.error("Another Trader already owns the execution lease")
                    self.shutdown.failed = True
        except Exception:
            self.shutdown.failed = True
            logger.exception("%s service failed", self.shutdown.name)
        finally:
            self.request_stop()
            await self.shutdown.join("accounts and workers", jobs)
            await self.shutdown.finish(renewer, self.leader, self.repository, watcher)
        return not self.failed

    async def _serve(self, jobs):
        logger.info("Trader leader acquired: %s", self.instance_id)
        jobs.extend([
            asyncio.create_task(self._heartbeat(), name="trader-heartbeat"),
            asyncio.create_task(self._monitor_legacy_owner(), name="trader-legacy-owner"),
            asyncio.create_task(self._supervise("intraday_options", self._run_options), name="trader-options"),
            asyncio.create_task(self._supervise("contract_simulation", self._run_simulation), name="trader-simulation"),
            asyncio.create_task(self._supervise("paper_trade", self._run_paper), name="trader-paper"),
            asyncio.create_task(self._supervise("live_monitor", self._run_live), name="trader-live"),
        ])
        for venue in ("paper", "live"):
            jobs.append(asyncio.create_task(
                self._supervise(f"{venue}_alerts", partial(self._fill_alerts, venue)), name=f"trader-{venue}-alerts",
            ))
        await self.stop_event.wait()
