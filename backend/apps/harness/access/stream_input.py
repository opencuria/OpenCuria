"""The writes to one stream of a runner that resumes its streams."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable, Coroutine
from typing import Any

import structlog

from common.generated import realtime_runner as runner_events

from .base import StreamClosedError
from .stream_calls import STREAM_CALL_TIMEOUT, StreamCalls, confirmed_or_closed

log = structlog.get_logger(__name__)

#: Seconds (while the runner is connected) until a write that is not taken
#: fails the stream.
WRITE_BUDGET = 60.0
#: Most writes under way at once, those of callers that gave up included.
MAX_PENDING_WRITES = 16


class StreamWriter:
    """Numbers the writes of a stream; each is applied once and in order.

    A write goes on when its caller is cancelled: its bytes may already be in
    the process, and the next write must follow it without a gap. A write whose
    fate stays unknown therefore ends the stream.
    """

    def __init__(
        self,
        calls: StreamCalls,
        identity: runner_events.StreamClose,
        *,
        fail: Callable[[str], None],
    ) -> None:
        """Write to the stream *identity* names; *fail* ends it with a reason."""
        self._calls = calls
        self._identity = identity
        self._fail = fail
        self._order = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._ended: str | None = None
        #: Number of the last write the runner took.
        self.acknowledged = 0

    async def write(self, data: bytes) -> None:
        """Write *data*; return once the runner has it.

        Raises:
            StreamClosedError: The stream takes no input any more.
        """
        if len(self._tasks) >= MAX_PENDING_WRITES:
            raise StreamClosedError("the stream does not take its input")
        task = self._start(self._write(data))
        await asyncio.wait({task})
        if task.cancelled():
            raise StreamClosedError(self._ended or "the stream is closed")
        task.result()

    async def write_eof(self) -> None:
        """End the input after all writes; wait only a moment for it."""
        await asyncio.wait(
            {self._start(self._write_eof())}, timeout=STREAM_CALL_TIMEOUT
        )

    def stop(self) -> None:
        """Give up what is not written yet: the stream is over."""
        self._ended = self._ended or "the stream is closed"
        for task in self._tasks:
            if task is not asyncio.current_task():
                task.cancel()

    def _start(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.get_running_loop().create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return task

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            # Its caller may be gone; the stream itself knows the failure.
            task.exception()

    async def _write(self, data: bytes) -> None:
        payload: runner_events.StreamInput = {
            "connection_id": self._identity["connection_id"],
            "workspace_id": self._identity["workspace_id"],
            "data": base64.b64encode(data).decode("ascii"),
        }
        async with self._order:
            if self._ended is not None:
                raise StreamClosedError(self._ended)
            payload["sequence"] = self.acknowledged + 1
            try:
                ack, _connection = await self._calls.repeated(
                    runner_events.WORKSPACE_STREAM_INPUT,
                    payload,
                    budget=WRITE_BUDGET,
                    settled=confirmed_or_closed,
                )
            except Exception as exc:
                self._ended = f"send failed: {exc}"
                self._fail(self._ended)
                raise StreamClosedError(self._ended) from exc
            if ack.get("ok") is not True:
                # The process ended; its last output and exit code follow.
                self._ended = f"send rejected: {ack.get('error', 'closed')}"
                raise StreamClosedError(self._ended)
            self.acknowledged += 1

    async def _write_eof(self) -> None:
        async with self._order:
            if self._ended is not None:
                return
            self._ended = "the input of the stream is closed"
            try:
                await self._calls.repeated(
                    runner_events.WORKSPACE_STREAM_CLOSE,
                    {**self._identity, "eof": True},
                    budget=WRITE_BUDGET,
                    settled=confirmed_or_closed,
                )
            except Exception:
                # Best effort: the close notice or the reader's EOF still ends it.
                log.info(
                    "stream_eof_failed",
                    connection_id=self._identity["connection_id"],
                    exc_info=True,
                    secret_safe=True,
                )
