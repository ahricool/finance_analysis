"""Token-checked renewable Redis leader lock."""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from redis.exceptions import RedisError, ResponseError, WatchError

from finance_analysis.core import shutdown
from finance_analysis.integrations.market_data.realtime_state.keys import LEADER_LOCK_KEY

logger = logging.getLogger(__name__)


def service_redis(url):
    """Set transport limits only for the two elected daemons, including reconnects."""
    from redis.asyncio import Redis
    from redis.asyncio.retry import Retry
    from redis.backoff import NoBackoff

    client = Redis.from_url(url, decode_responses=True)
    # Apply after parsing (URL query options otherwise take precedence). The pool
    # creates connections lazily. Never replay an EXEC whose reply was lost.
    client.connection_pool.connection_kwargs.update(
        socket_connect_timeout=2, socket_timeout=3, retry=Retry(NoBackoff(), 0),
        retry_on_timeout=False, retry_on_error=[], decode_responses=True,
    )
    return client


_RENEW_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('EXPIRE', KEYS[1], ARGV[2])
end
return 0
"""

_RELEASE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


class LeaderLock:
    def __init__(self, redis: Any, *, ttl_seconds: int, key: str = LEADER_LOCK_KEY, on_failure=None) -> None:
        self.redis = redis
        self.ttl_seconds = ttl_seconds
        self.key = key
        self.token = uuid.uuid4().hex
        self.acquired = False
        self._renew_lock = asyncio.Lock()
        self.on_failure = on_failure
        self.fenced = False

    def fence(self):
        if not self.fenced:
            self.fenced = True
            if self.on_failure:
                self.on_failure()

    async def acquire(self) -> bool:
        try:
            async with asyncio.timeout(min(shutdown.IO_SECONDS, self.ttl_seconds / 2)) as deadline:
                acquired = await self.redis.set(self.key, self.token, nx=True, ex=self.ttl_seconds)
                if asyncio.get_running_loop().time() >= deadline.when():
                    raise TimeoutError("Late lease acquisition response")
                self.acquired = bool(acquired)
                return self.acquired
        except Exception:
            self.fence()
            logger.exception("Unresolved Redis lease acquisition")
            raise

    async def renew(self, *, keepalive=False) -> bool:
        # Bound the queue wait too. An ambiguous response closes admission forever.
        # Only the periodic keeper may continue protecting already-admitted work.
        try:
            async with asyncio.timeout(min(shutdown.IO_SECONDS, self.ttl_seconds / 2)) as deadline:
                async with self._renew_lock:
                    if not self.acquired or (self.fenced and not keepalive):
                        return False
                    ok = await self.redis.eval(_RENEW_SCRIPT, 1, self.key, self.token, self.ttl_seconds)
                    if not ok:
                        self.acquired = False
                        self.fence()
                        return False
                    if asyncio.get_running_loop().time() >= deadline.when():
                        raise TimeoutError("Late lease renewal response")
                    return self.acquired and (keepalive or not self.fenced)
        except (Exception, asyncio.CancelledError):
            self.fence()
            logger.exception("Unresolved Redis lease renewal")
            raise

    async def release(self) -> bool:
        if not self.acquired:
            return False
        try:
            return bool(await shutdown.bounded_io(self.redis.eval(_RELEASE_SCRIPT, 1, self.key, self.token)))
        except Exception:
            logger.exception("Unresolved Redis lease release")
            raise
        finally:
            self.acquired = False


# Keep this interface narrow. Unknown commands must never bypass the token check.
_READS = {"get", "mget", "hgetall", "hmget", "zrange", "zrangebyscore", "zrevrangebyscore", "ttl"}
_WRITES = {"set", "delete", "expire", "hset", "hsetnx", "hdel", "zadd", "zrem", "eval"}


class ElectedRedis:
    """Daemon-only view. The raw connection remains private to lease operations."""

    def __init__(self, leader):
        self.leader = leader

    def pipeline(self, transaction=True):
        return _Pipeline(self.leader, transaction)

    async def aclose(self):
        await shutdown.bounded_io(self.leader.redis.aclose())

    def __getattr__(self, name):
        if name in _READS:
            async def read(*args, **kwargs):
                return await shutdown.bounded_io(getattr(self.leader.redis, name)(*args, **kwargs))
            return read
        if name in _WRITES:
            async def write(*args, **kwargs):
                pipe = self.pipeline()
                getattr(pipe, name)(*args, **kwargs)
                return (await pipe.execute())[0]
            return write
        raise AttributeError(name)


class CacheWriteError(RedisError):
    """A confirmed cache error. The caller handles it without losing the daemon lease."""


class _Pipeline:
    """Buffer ordinary commands until WATCH. Extend existing bar CAS transactions
    with the same watch, without splitting their read/modify/write sequence.
    """

    def __init__(self, leader, transaction):
        self.leader = leader
        self.transaction = transaction
        self.commands = []
        self.watched = None
        self.reading = False
        self.deadline = None
        self.attempts = 0

    async def __aenter__(self):
        self.deadline = asyncio.get_running_loop().time() + shutdown.IO_SECONDS
        self.watched = self.leader.redis.pipeline(transaction=True)
        async with asyncio.timeout_at(self.deadline):
            await self.watched.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await shutdown.bounded_io(self.watched.__aexit__(*exc))

    async def _guard(self, pipe, keys=()):
        leader = self.leader
        await pipe.watch(leader.key, *keys)
        if await pipe.get(leader.key) != leader.token:
            leader.acquired = False
            leader.fence()
            raise RuntimeError("Redis write rejected: ownership changed")
        if leader.fenced or not leader.acquired:
            raise RuntimeError("Redis write rejected: lease fenced")

    async def _contention(self):
        # A confirmed abort can be caused by our own EXPIRE or by a successor.
        if not await self.leader.renew():
            raise RuntimeError("Redis write rejected: ownership changed")
        raise CacheWriteError("Redis write contention")

    async def watch(self, *keys):
        if self.deadline is None:
            raise RuntimeError("WATCH requires a pipeline context")
        self.attempts += 1
        async with asyncio.timeout_at(self.deadline):
            if self.attempts > 3:
                await self._contention()
            await self._guard(self.watched, keys)
            self.reading = True

    def multi(self):
        if not self.reading:
            raise RuntimeError("MULTI requires a successful WATCH")
        self.watched.multi()
        self.reading = False

    def __getattr__(self, name):
        if name not in _READS | _WRITES:
            raise AttributeError(name)
        if self.reading:
            if name not in _READS:
                raise RuntimeError("Write before MULTI")

            async def read(*args, **kwargs):
                async with asyncio.timeout_at(self.deadline):
                    return await getattr(self.watched, name)(*args, **kwargs)
            return read

        def queue(*args, **kwargs):
            self.commands.append((name, args, kwargs))
            return self
        return queue

    async def execute(self):
        commands, self.commands = self.commands, []
        writing = any(name in _WRITES for name, _, _ in commands)
        if self.reading:
            raise RuntimeError("EXEC before MULTI")
        if not writing and not self.attempts:
            pipe = self.leader.redis.pipeline(transaction=self.transaction)
            for name, args, kwargs in commands:
                getattr(pipe, name)(*args, **kwargs)
            return await shutdown.bounded_io(pipe.execute())

        # A cancelled background producer must still observe its EXEC outcome.
        try:
            return await shutdown.join_owned(asyncio.create_task(self._commit(commands)))
        except Exception:
            # A producer loop may swallow ordinary Redis errors and restart.
            # _commit already fenced ambiguous writes, preserve parent cancellation.
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError from None
            raise

    async def _commit(self, commands):
        try:
            deadline = self.deadline or asyncio.get_running_loop().time() + shutdown.IO_SECONDS
            async with asyncio.timeout_at(deadline):
                for attempt in range(3):
                    try:
                        if self.attempts:
                            return await self._execute(self.watched, commands)
                        async with self.leader.redis.pipeline(transaction=True) as pipe:
                            await self._guard(pipe)
                            pipe.multi()
                            return await self._execute(pipe, commands)
                    except WatchError as exc:
                        # redis-py also reports connection loss as WatchError.
                        # Only a null EXEC reply proves that no write took place.
                        if str(exc) != "Watched variable changed.":
                            raise RuntimeError("Ambiguous EXEC response") from exc
                        if self.attempts:
                            raise  # repository replans under its total context deadline
                        if attempt == 2:
                            await self._contention()
        except (WatchError, CacheWriteError):
            raise
        except Exception:
            self.leader.fence()
            logger.exception("Redis write failed or unresolved, refusing replay")
            raise

    async def _execute(self, pipe, commands):
        if self.leader.fenced or not self.leader.acquired:
            raise RuntimeError("Redis write rejected: lease fenced")
        if self.deadline is not None and asyncio.get_running_loop().time() >= self.deadline:
            raise TimeoutError("Redis transaction deadline elapsed before EXEC")
        for name, args, kwargs in commands:
            getattr(pipe, name)(*args, **kwargs)
        try:
            return await pipe.execute()
        except ResponseError as exc:
            # EXEC returned an explicit command error. Other commands may have
            # succeeded, so never retry the batch here. Lease errors stay fatal.
            raise CacheWriteError("Redis cache command failed") from exc
