"""Explicit supervision of execution-process background work."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Awaitable, Callable, Coroutine

import structlog

from apps.harness.repositories.run_fence import RunOwnershipLostError
from common.postgresql.threads import database_thread
from common.write_fence import current_write_fence, write_fence

log = structlog.get_logger(__name__)


class BackgroundTaskSupervisor:
    """Retain tasks through teardown and close admission with one shutdown owner.

    Domain services decide which work to cancel. The supervisor drains remaining
    persistence/hold-release work, including tasks scheduled by done callbacks.
    It never discovers tasks through event-loop or coroutine introspection.
    """

    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[object]] = set()
        self._shutdown: asyncio.Task[None] | None = None

    @property
    def closing(self) -> bool:
        """Admission stays closed after shutdown begins, including after drain."""
        return self._shutdown is not None

    @property
    def busy(self) -> bool:
        """Whether supervised work is still in progress."""
        return bool(self._tasks)

    def spawn(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        """Start and track *coro* detached from the request's asgiref executor.

        ``sync_to_async`` inherits the request's ``CurrentThreadExecutor``
        via contextvars. When the response is sent that executor is marked
        broken, so a fire-and-forget run would fail with
        ``CurrentThreadExecutor already quit or is broken``. A fresh
        context plus ``database_thread`` gives the task its own
        ORM thread for the rest of the run. Only the write fence of the run
        that starts the task carries over: its work writes for that run.
        """
        entered = False
        fence = current_write_fence()

        async def owned() -> None:
            nonlocal entered
            entered = True
            with write_fence(fence):
                async with database_thread():
                    await coro

        task = asyncio.create_task(owned(), context=contextvars.Context())

        def close_unstarted(done: asyncio.Task[object]) -> None:
            if done.cancelled() and not entered and isinstance(coro, Coroutine):
                coro.close()

        task.add_done_callback(close_unstarted)
        self.track(task)
        return task

    def track(self, task: asyncio.Task[object]) -> None:
        """Take ownership of a task before the caller can suspend."""
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task[object]) -> None:
        self._tasks.discard(task)
        error = None if task.cancelled() else task.exception()
        if isinstance(error, RunOwnershipLostError):
            # Its run was deleted or moved on: nothing is left to do for it here.
            log.info("harness_supervised_task_superseded")
        elif error is not None:
            log.error("harness_supervised_task_failed", error=str(error))

    async def shutdown(self, settle: Callable[[], Awaitable[None]]) -> None:
        """Join one shutdown even when its caller receives another cancellation."""
        if self._shutdown is None:
            self._shutdown = asyncio.create_task(self._settle_and_drain(settle))
        try:
            await asyncio.shield(self._shutdown)
        except asyncio.CancelledError:
            while not self._shutdown.done():
                try:
                    await asyncio.shield(self._shutdown)
                except asyncio.CancelledError:
                    continue
            # Retrieve a teardown failure without replacing caller cancellation.
            if not self._shutdown.cancelled():
                self._shutdown.exception()
            raise

    async def _settle_and_drain(self, settle: Callable[[], Awaitable[None]]) -> None:
        try:
            await settle()
        finally:
            await self._drain()

    async def _drain(self) -> None:
        # A completion callback can create a finalizer/holder-release task
        # after its source task leaves the set. Yield before declaring drain.
        while True:
            await asyncio.sleep(0)
            pending = tuple(self._tasks)
            if not pending:
                return
            await asyncio.gather(*pending, return_exceptions=True)
