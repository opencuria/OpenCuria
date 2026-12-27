"""A fake Socket.IO transport between an accessor and its runner."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from apps.harness.access.runner_accessor import RunnerWorkspaceAccessor


class FakeTransport:
    """Records emits and lets tests inject runner replies."""

    def __init__(self) -> None:
        self.emitted: list[tuple[str, dict[str, Any]]] = []
        self.auto_reply: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None
        self.event = asyncio.Event()

    async def __call__(self, event: str, payload: dict[str, Any]) -> None:
        """Receive one event the backend sends to the runner."""
        self.emitted.append((event, payload))
        self.event.set()
        if self.auto_reply is not None:
            await self.auto_reply(event, payload)


def accessor_over(transport: FakeTransport, **kwargs: Any) -> RunnerWorkspaceAccessor:
    """Return an accessor of workspace ``ws-1`` that sends to *transport*."""
    return RunnerWorkspaceAccessor("ws-1", emit=transport, **kwargs)


def emitted_payload(transport: FakeTransport, event: str) -> dict[str, Any]:
    """Return the payload of the first *event* that was sent."""
    for emitted_event, payload in transport.emitted:
        if emitted_event == event:
            return payload
    raise AssertionError(f"event {event} was not emitted")
