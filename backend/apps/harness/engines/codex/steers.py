"""Deliver the user's messages into a running Codex turn."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from apps.harness.contracts.handover import PauseGate
from apps.harness.contracts.steering import SteerEntry, SteeringChannel

from .protocol import CodexRPCError, Message

_POLL_SECONDS = 0.05

#: Turns a message into Codex input, with the files it names.
MessageInput = Callable[[SteerEntry], Awaitable[list[dict[str, Any]]]]


class SteerRpc(Protocol):
    """The protocol call that delivers a steering message."""

    async def request(self, method: str, params: Message) -> Message:
        """Await one correlated reply."""
        ...


class SteerFeed:
    """Sends queued messages one after the other and follows which were read.

    Codex accepts a message at once, but its model reads it with the next
    request. Until then the message only lives in the process.
    """

    def __init__(
        self, gate: PauseGate, channel: SteeringChannel | None, to_input: MessageInput
    ) -> None:
        """Take messages from *channel*; none are taken while the turn leaves."""
        self._gate, self._channel, self._to_input = gate, channel, to_input
        #: What Codex accepted and the model has not read, by the id it has.
        self._unread: dict[str, list[SteerEntry]] = {}
        self._task: asyncio.Task[None] | None = None
        self._sending = False
        self._closed = False

    def unread(self) -> list[SteerEntry]:
        """Return the accepted messages the model has not read."""
        return [entry for entries in self._unread.values() for entry in entries]

    def expect(self, entries: list[SteerEntry]) -> str:
        """Return the id under which the turn's input takes *entries* along."""
        key = str(uuid.uuid4())
        if entries:
            self._unread[key] = entries
        return key

    def start(self, rpc: SteerRpc, thread: str, turn: str) -> None:
        """Begin to deliver messages into *turn*."""
        if self._channel is not None:
            self._task = asyncio.create_task(
                self._deliver(rpc, self._channel, thread, turn)
            )

    def observe(self, method: str, params: Message) -> None:
        """Note that the model read a message."""
        item: Message = params.get("item") or {}
        if method.startswith("item/") and item.get("type") == "userMessage":
            self._unread.pop(str(item.get("clientId") or ""), None)

    def check(self) -> None:
        """Raise what ended the delivery, if it failed."""
        if self._task is not None and self._task.done():
            self._task.result()

    async def finish(self) -> None:
        """Stop; a message that was sent already is settled first.

        Raises:
            Exception: When its acceptance or its place in the chat is uncertain.
        """
        self._closed = True
        task = self._task
        if task is None:
            return
        if not self._sending:
            task.cancel()
        # Cancelled here it would be forgotten although Codex has it.
        await asyncio.wait({task})
        if not task.cancelled():
            task.result()

    async def abandon(self) -> None:
        """Stop at once; Codex is about to end."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _deliver(
        self, rpc: SteerRpc, channel: SteeringChannel, thread: str, turn: str
    ) -> None:
        while not self._closed and not self._gate.leaving:
            # next() and take() count a message as delivered before Codex has it.
            pending = channel.pending()
            entry = channel.reserve(pending[0].id) if pending else None
            if entry is None:
                await asyncio.sleep(_POLL_SECONDS)
                continue
            self._gate.begin()
            try:
                if not await self._send(rpc, channel, entry, thread, turn):
                    return  # Codex takes none now: they begin the next turn.
            finally:
                self._gate.end()

    async def _send(
        self,
        rpc: SteerRpc,
        channel: SteeringChannel,
        entry: SteerEntry,
        thread: str,
        turn: str,
    ) -> bool:
        """Send one reserved message; return whether Codex accepted it."""
        key = str(uuid.uuid4())
        try:
            content = await self._to_input(entry)
            self._sending = True
            self._unread[key] = [entry]
            await rpc.request(
                "turn/steer",
                {
                    "threadId": thread,
                    "expectedTurnId": turn,
                    "clientUserMessageId": key,
                    "input": content,
                },
            )
        except CodexRPCError:
            self._unread.pop(key, None)
            channel.release(entry.id)
            return False
        except BaseException:
            channel.release(entry.id, uncertain=self._sending)
            raise
        else:
            await channel.acknowledge(entry.id)
            return True
        finally:
            self._sending = False
