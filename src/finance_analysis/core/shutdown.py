"""Lifecycle helpers for elected asyncio services. Bound safe I/O, never abandon writers."""
import asyncio
import contextvars
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import logging
import os
import time

logger = logging.getLogger(__name__)
IO_SECONDS = 5.0
DRAIN_WARNING_SECONDS = 15.0


def configure_daemon_database():
    """Limit libpq waits in these two CLI processes only. Explicit settings take precedence."""
    os.environ.setdefault("PGCONNECT_TIMEOUT", "10")
    os.environ.setdefault("PGOPTIONS", "-c lock_timeout=30000 -c statement_timeout=120000")


class ServiceExecutor(ThreadPoolExecutor):
    """CLI-owned executor. Track native futures even if an asyncio reader is cancelled."""

    def __init__(self):
        super().__init__()
        self.pending = set()
        self.idle = asyncio.Event()
        self.idle.set()

    def submit(self, fn, /, *args, **kwargs):
        loop = asyncio.get_running_loop()
        future = super().submit(fn, *args, **kwargs)
        self.idle.clear()
        self.pending.add(future)
        future.add_done_callback(lambda done: loop.call_soon_threadsafe(self._complete, done))
        return future

    def _complete(self, future):
        self.pending.discard(future)
        if not self.pending:
            self.idle.set()

    async def drain(self):
        while self.pending:
            await self.idle.wait()


async def bounded_io(operation):
    """Only for cancellable I/O. Never wrap exchange submission or a thread in this."""
    async with asyncio.timeout(IO_SECONDS) as deadline:
        result = await operation
    if deadline.expired():
        raise TimeoutError("I/O deadline elapsed during cancellation cleanup")
    return result


async def pause(stop, seconds):
    if not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), seconds)
        except TimeoutError:
            pass
    return stop.is_set()


async def interruptible_read(stop, read, timeout):
    """Only for cancellable reads (Event.wait and websocket.recv), never writes."""
    if stop.is_set():
        return None
    reader = asyncio.create_task(read())
    stopping = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait((reader, stopping), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        return reader.result() if reader.done() else None
    finally:
        for task in (reader, stopping):
            task.cancel()
        await asyncio.gather(reader, stopping, return_exceptions=True)


async def join_thread(fn, *args, **kwargs):
    """A cancelled parent must still own a submitted thread until it exits."""
    call = partial(contextvars.copy_context().run, fn, *args, **kwargs)
    task = asyncio.get_running_loop().run_in_executor(None, call)
    return await join_owned(task)


async def join_owned(task):
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # A task group may also be cancelling its children on sibling failure.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()
        raise


class Shutdown:
    def __init__(self, name):
        self.name = name
        self.stop = asyncio.Event()
        self.drained = asyncio.Event()
        self.failed = False
        self.stage = "startup"
        self.started = None
        self.executor = None

    def request(self):
        if self.started is None:
            self.started = time.monotonic()
            logger.info("%s stopping", self.name)
            self.stop.set()

    async def watch(self):
        await self.stop.wait()
        self.request()
        while True:
            await asyncio.sleep(DRAIN_WARNING_SECONDS)
            # Elapsed time alone does not determine the final exit status.
            pending = []
            for task in asyncio.all_tasks():
                if task is asyncio.current_task():
                    continue
                frames = task.get_stack(limit=1)
                location = f"{frames[0].f_code.co_name}:{frames[0].f_lineno}" if frames else "unknown"
                pending.append(f"{task.get_name()}({task.cancelling()})@{location}")
            logger.warning("%s unresolved drain stage=%s elapsed=%.1fs native_pending=%s tasks(cancelling)=%s",
                           self.name, self.stage, time.monotonic() - self.started,
                           len(self.executor.pending) if self.executor else "unknown", sorted(pending))

    async def step(self, stage, operation):
        self.stage = stage
        started = time.monotonic()
        try:
            if await operation is False:
                self.failed = True
                logger.error("%s failed stage=%s", self.name, stage)
        except Exception:
            self.failed = True
            logger.exception("%s failed stage=%s", self.name, stage)
        finally:
            logger.info("%s stage=%s elapsed=%.3fs", self.name, stage, time.monotonic() - started)

    async def join(self, stage, tasks, *, cancel=False, cancelled_ok=False):
        async def drain():
            if cancel:
                for task in tasks:
                    task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for task, result in zip(tasks, results):
                if (cancel or cancelled_ok) and isinstance(result, asyncio.CancelledError):
                    continue
                if isinstance(result, BaseException):
                    self.failed = True
                    logger.error("%s task failed: %s", self.name, task.get_name(), exc_info=result)

        await self.step(stage, drain())

    async def finish(self, renewer, leader, repository, watcher):
        # Do not release while a cancelled to_thread await still owns native work.
        if self.executor:
            await self.step("native workers", self.executor.drain())
        self.drained.set()
        if renewer is not None:
            await self.join("lease", [renewer])
            if leader.acquired:
                await self.step("release", leader.release())
            else:
                self.failed = True
        await self.step("redis", bounded_io(repository.close()))
        if self.executor:
            await self.step("native transport cleanup", self.executor.drain())
        await self.join("watchdog", [watcher], cancel=True)
        logger.info("%s stopped failed=%s", self.name, self.failed)
