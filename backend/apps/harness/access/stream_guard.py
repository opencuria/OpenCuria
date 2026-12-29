"""Notice when the open streams of an accessor have lost their runner.

Losing the connection ends nothing: the runner keeps the streams and sends what
is missing after its return. This guard ends the streams that cannot go on: the
runner stays away too long, or was started again and has not kept a stream.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping

import structlog

from apps.runners.exceptions import RunnerOfflineError
from apps.runners.services.infra.runner_links import RunnerLink
from common.generated import realtime_runner as runner_events

from .stream_calls import StreamCalls, confirmed_or_closed
from .stream_state import StreamState

log = structlog.get_logger(__name__)

#: Seconds (while the runner is connected) within which a runner that was
#: started again has to tell whether it still has a stream.
PROBE_BUDGET = 60.0


class StreamGuard:
    """Follows the runner of one accessor while streams are open."""

    def __init__(
        self,
        calls: StreamCalls,
        workspace_id: str,
        streams: Mapping[str, StreamState],
        *,
        fail: Callable[[StreamState, str], None],
    ) -> None:
        """Watch *streams*; *fail* ends one with a reason."""
        self._calls = calls
        self._workspace_id = workspace_id
        self._streams = streams
        self._fail = fail
        self._task: asyncio.Task[None] | None = None
        self._probes: set[asyncio.Task[None]] = set()
        self._none_open: asyncio.Future[None] | None = None

    def _open(self) -> list[StreamState]:
        return [
            state
            for state in self._streams.values()
            if state.runner is not None and not state.closed
        ]

    def update(self) -> None:
        """Start following when a stream opened, stop after the last one."""
        streams = self._open()
        if not streams:
            if self._none_open is not None and not self._none_open.done():
                self._none_open.set_result(None)
            return
        link = self._calls.link
        ending = self._none_open is None or self._none_open.done()
        if link is not None and (ending or self._task is None or self._task.done()):
            loop = asyncio.get_running_loop()
            self._none_open = loop.create_future()
            self._task = loop.create_task(self._follow(link, self._none_open))

    async def _follow(self, link: RunnerLink, none_open: asyncio.Future[None]) -> None:
        with link.watched():
            while not none_open.done():
                try:
                    revision = await link.ready(none_open)
                except RunnerOfflineError:
                    for state in self._open():
                        self._fail(state, "the runner is offline")
                    return
                for state in self._open():
                    self._check(link, state)
                await link.changed(revision, none_open)

    def _check(self, link: RunnerLink, state: StreamState) -> None:
        """End a stream that did not survive, ask about one that may not have."""
        before, now = state.runner, link.connection
        if before is None:
            return
        if not before.resumes or not now.resumes:
            # LEGACY(runner-without-capabilities): a stream ends with its session.
            if before.sid != now.sid:
                self._fail(state, "the runner connection was lost")
            return
        if before.process_epoch == now.process_epoch:
            return
        if state.kind == "tcp":
            self._fail(state, "the runner was restarted")
            return
        state.runner = now
        task = asyncio.get_running_loop().create_task(self._probe(state))
        self._probes.add(task)
        task.add_done_callback(self._probes.discard)

    async def _probe(self, state: StreamState) -> None:
        """Ask a runner that was started again whether it still has the stream.

        An empty write only asks: it takes no number and reaches no process.
        """
        payload: runner_events.StreamInput = {
            "connection_id": state.connection_id,
            "workspace_id": self._workspace_id,
            "data": "",
        }
        try:
            ack, _connection = await self._calls.repeated(
                runner_events.WORKSPACE_STREAM_INPUT,
                payload,
                budget=PROBE_BUDGET,
                settled=confirmed_or_closed,
            )
        except Exception:
            log.warning(
                "stream_probe_failed",
                connection_id=state.connection_id,
                exc_info=True,
                secret_safe=True,
            )
            self._fail(
                state,
                "the runner was restarted and did not say whether it kept the stream",
            )
            return
        if ack.get("ok") is not True:
            self._fail(state, "the runner was restarted and lost the stream")
