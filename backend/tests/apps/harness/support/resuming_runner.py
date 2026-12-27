"""A runner whose streams outlive its connection, as the contract describes it.

It applies each input number once, starts and closes an id once, and answers a
closed or unknown stream with ``closed``. Tests break its connection, restart it
and lose single messages or acknowledgements.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import pytest

from apps.harness.access import stream_calls
from apps.harness.access.runner_accessor import RunnerWorkspaceAccessor
from apps.harness.access.runner_streams import route_stream_closed, route_stream_output
from apps.runners.services.infra import runner_links
from common.runner_reply_relay import ReplyDelivery
from tests.support.runner_links import RunnerRow

START = "workspace:stream_start"
INPUT = "workspace:stream_input"
CLOSE = "workspace:stream_close"

Ack = dict[str, Any]


def fast_reconnects(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shorten every pause between two looks at a runner."""
    monkeypatch.setattr(runner_links, "WATCH_SECONDS", 0.02)
    monkeypatch.setattr(runner_links, "_FRESH_SECONDS", 0.02)
    monkeypatch.setattr(stream_calls, "_RETRY_SECONDS", 0.005)
    monkeypatch.setattr(stream_calls, "_RETRY_MAX_SECONDS", 0.02)


@dataclass
class RunnerStream:
    """One stream at the runner."""

    start: dict[str, Any]
    input: bytes = b""
    sequence: int = 0
    eof: bool = False
    sent: dict[str, int] = field(default_factory=lambda: {"stdout": 0, "stderr": 0})


class ResumingRunner(RunnerRow):
    """The runner side of ``workspace:stream_*``."""

    def __init__(self, *, resumes: bool = True) -> None:
        super().__init__(resumes=resumes)
        self.link = self.links.link(self.read())
        self.streams: dict[str, RunnerStream] = {}
        self.closed: set[str] = set()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        #: What happens to the next calls instead of an ordinary answer.
        self.faults: list[Callable[[Ack], Ack]] = []
        #: Set while calls are handled; cleared: they hang.
        self.answering = asyncio.Event()
        self.answering.set()
        self._called = asyncio.Condition()

    def accessor(self, **options: Any) -> RunnerWorkspaceAccessor:
        """Return an accessor that reaches this runner over its link."""
        return RunnerWorkspaceAccessor(
            "ws-1", emit=self.emit, call=self.call, link=self.link, **options
        )

    async def emit(self, event: str, payload: Any) -> None:
        """Stream control never uses events without an acknowledgement."""
        raise AssertionError(f"unexpected {event}")

    def call(
        self, event: Any, payload: Any, timeout: float | None = None
    ) -> Awaitable[Ack]:
        """Receive one call; *timeout* is the runner's own deadline."""
        del timeout
        return self._receive(event, payload)

    async def _receive(self, event: Any, payload: Any) -> Ack:
        self.link.reach(self.read())
        self.calls.append((str(event), dict(payload)))
        async with self._called:
            self._called.notify_all()
        await self.answering.wait()
        ack = self._handle(str(event), payload)
        return self.faults.pop(0)(ack) if self.faults else ack

    def _handle(self, event: str, payload: dict[str, Any]) -> Ack:
        connection_id = str(payload["connection_id"])
        stream = self.streams.get(connection_id)
        if event == START:
            if stream is not None:
                return {"ok": True, "resumed": True}
            if connection_id in self.closed:
                return {"ok": False, "closed": True, "error": "closed"}
            self.streams[connection_id] = RunnerStream(dict(payload))
            return {"ok": True}
        if stream is None:
            if event == CLOSE:
                self.closed.add(connection_id)
            return {"ok": False, "closed": True, "error": "unknown stream"}
        if event == CLOSE and payload.get("eof"):
            stream.eof = True
        elif event == CLOSE:
            del self.streams[connection_id]
            self.closed.add(connection_id)
            return {"ok": True, "closed": True}
        elif payload["data"]:
            self._apply(stream, payload)
        return {"ok": True}

    @staticmethod
    def _apply(stream: RunnerStream, payload: dict[str, Any]) -> None:
        # Without a number (as runners before 1.0 get it) every copy is new.
        sequence = payload.get("sequence", stream.sequence + 1)
        assert sequence <= stream.sequence + 1, "an input number was left out"
        if sequence == stream.sequence + 1:
            stream.sequence = sequence
            stream.input += base64.b64decode(payload["data"])

    def restart(self, *, keep: bool) -> None:
        """Come back as another process, with or without the streams."""
        if not keep:
            self.streams.clear()
        self.connect(f"process-{len(self.calls)}-restarted")

    async def called(self, event: str, times: int = 1) -> None:
        """Wait until *event* was called *times* times."""
        async with asyncio.timeout(2), self._called:
            await self._called.wait_for(
                lambda: [name for name, _ in self.calls].count(event) >= times
            )

    async def output(
        self, connection_id: str, data: bytes, *, stream: str = "stdout"
    ) -> ReplyDelivery:
        """Send the next output of a stream."""
        sent = self.streams[connection_id].sent
        delivery = await self.output_at(
            connection_id, data, sent[stream], stream=stream
        )
        sent[stream] += len(data)
        return delivery

    async def output_at(
        self, connection_id: str, data: bytes, position: int, *, stream: str = "stdout"
    ) -> ReplyDelivery:
        """Send output that begins at *position*."""
        return await route_stream_output(
            {
                "connection_id": connection_id,
                "workspace_id": "ws-1",
                "stream": stream,
                "data": base64.b64encode(data).decode("ascii"),
                "position": position,
            }
        )

    async def end(self, connection_id: str, exit_code: int = 0) -> ReplyDelivery:
        """Report the end of a stream's process."""
        return await route_stream_closed(
            {
                "connection_id": connection_id,
                "workspace_id": "ws-1",
                "exit_code": exit_code,
            }
        )


def lost(ack: Ack) -> Ack:
    """Lose the acknowledgement of a call that was handled."""
    raise TimeoutError(f"lost {ack}")


def refused(ack: Ack) -> Ack:
    """Answer that the call cannot be served at the moment."""
    del ack
    return {"ok": False, "error": "busy"}
