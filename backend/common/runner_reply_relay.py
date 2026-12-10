"""Ephemeral runner replies shared by API and execution processes.

The API adapter authenticates the runner before calling the application reply router.
Each peer then applies the existing domain ownership and correlation checks in
its own process. Payloads (including file/stream chunks) stay on Redis pub/sub;
only run commands, never RPC data, belong in the durable execution queue.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog
from pydantic import JsonValue, TypeAdapter, ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError

log = structlog.get_logger(__name__)

#: A runner reply payload (a JSON object).
ReplyData = dict[str, JsonValue]
ReplyDispatcher = Callable[[str, ReplyData, str], Awaitable[bool]]
ReplyOwnership = Callable[[str, ReplyData], bool]
DisconnectHandler = Callable[[str], Awaitable[None]]

_ENVELOPE = TypeAdapter[ReplyData](ReplyData)


@dataclass(frozen=True)
class ReplyRouting:
    """What one process does with runner replies.

    ``events`` are the reply events it relays; ``dispatch`` runs the local
    consumer (True when it took the reply); ``owns`` tells whether this process
    holds the correlated request or stream; ``disconnected`` fails the local
    streams of a runner whose transport is gone.
    """

    events: frozenset[str]
    dispatch: ReplyDispatcher
    owns: ReplyOwnership
    disconnected: DisconnectHandler


class RunnerReplyRelay:
    """A process peer with explicit routing dependencies and bounded ACK waits."""

    def __init__(
        self,
        redis_url: str,
        routing: ReplyRouting,
        *,
        channel: str = "opencuria:runner-replies",
        timeout: float = 5.0,
    ) -> None:
        self._redis = Redis.from_url(redis_url, decode_responses=True)
        self._routing = routing
        self._channel = channel
        self._peer_id = uuid.uuid4().hex
        self._acks = f"{channel}:{self._peer_id}"
        self._timeout = timeout
        self._pubsub = self._redis.pubsub()
        self._task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[bool]] = {}
        self._closed = False

    async def start(self) -> None:
        """Subscribe before accepting commands, so the first reply cannot race."""
        if self._task is not None:
            return
        if self._closed:
            raise RuntimeError("A stopped runner reply relay cannot be restarted")
        await self._redis.ping()
        await self._pubsub.subscribe(self._channel, self._acks)
        for _ in range(2):
            message = await self._pubsub.get_message(
                ignore_subscribe_messages=False, timeout=self._timeout
            )
            if message is None or message.get("type") != "subscribe":
                raise RuntimeError("Runner reply subscription was not acknowledged")
        self._task = asyncio.create_task(self._listen(), name="runner-reply-relay")

    async def route(self, event: str, data: ReplyData, runner_id: str) -> bool:
        """Deliver locally or to the peer owning the correlated request/stream."""
        if event not in self._routing.events or not runner_id:
            return False
        if await self._routing.dispatch(event, data, runner_id):
            return True
        return await self.forward(event, data, runner_id)

    async def forward(self, event: str, data: ReplyData, runner_id: str) -> bool:
        """Forward an authenticated reply already declined by the local consumer."""
        if event not in self._routing.events or not runner_id:
            return False
        if self._task is None or self._closed:
            return False
        correlation = uuid.uuid4().hex
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[correlation] = future
        try:
            listeners = await self._redis.publish(
                self._channel,
                json.dumps(
                    {
                        "kind": "reply",
                        "origin": self._peer_id,
                        "correlation": correlation,
                        "runner_id": runner_id,
                        "event": event,
                        "data": data,
                    }
                ),
            )
            if listeners <= 1:
                return False
            return await asyncio.wait_for(future, self._timeout)
        except (TimeoutError, RedisError):
            log.warning("runner_reply_relay_unavailable", reply_event=event)
            return False
        finally:
            self._pending.pop(correlation, None)
            if not future.done():
                future.cancel()

    async def runner_disconnected(self, runner_id: str) -> None:
        """Broadcast transport loss; the publishing peer already failed locally."""
        if self._task is None or self._closed:
            return
        await self._redis.publish(
            self._channel,
            json.dumps(
                {
                    "kind": "disconnected",
                    "origin": self._peer_id,
                    "runner_id": runner_id,
                }
            ),
        )

    async def _listen(self) -> None:
        while not self._closed:
            try:
                async for message in self._pubsub.listen():
                    await self._handle(message)
            except asyncio.CancelledError:
                raise
            except RedisError:
                # Redis reconnects and resubscribes this pubsub on the next read.
                # In-flight replies have bounded waits and are never replayed.
                log.warning("runner_reply_relay_reconnecting")
                self._wake_pending()
                await asyncio.sleep(0.5)

    async def _handle(self, message: dict[str, object]) -> None:
        """Receive one pub/sub message; a bad envelope never stops the relay."""
        data = message.get("data")
        if message.get("type") != "message" or not isinstance(data, str):
            return
        try:
            envelope = _ENVELOPE.validate_json(data)
        except ValidationError:
            log.warning("runner_reply_relay_invalid_envelope")
            return
        try:
            await self._receive(envelope)
        except Exception:
            # Loop boundary: a failing local consumer must not end the relay.
            log.exception("runner_reply_relay_delivery_failed", secret_safe=True)

    async def _receive(self, fields: ReplyData) -> None:
        kind = fields.get("kind")
        if kind == "ack":
            future = self._pending.get(str(fields.get("correlation", "")))
            if future is not None and not future.done():
                future.set_result(fields.get("accepted") is True)
            return
        origin = fields.get("origin")
        runner_id = fields.get("runner_id")
        if (
            not isinstance(origin, str)
            or origin == self._peer_id
            or not isinstance(runner_id, str)
            or not runner_id
        ):
            return
        if kind == "disconnected":
            await self._routing.disconnected(runner_id)
        elif kind == "reply":
            await self._answer(origin, runner_id, fields)

    async def _answer(self, origin: str, runner_id: str, fields: ReplyData) -> None:
        """Dispatch a forwarded reply this process owns; acknowledge to *origin*."""
        event = fields.get("event")
        data = fields.get("data")
        correlation = fields.get("correlation")
        if (
            not isinstance(event, str)
            or event not in self._routing.events
            or not isinstance(data, dict)
            or not isinstance(correlation, str)
            or not self._routing.owns(event, data)
        ):
            return
        accepted = await self._routing.dispatch(event, data, runner_id)
        await self._redis.publish(
            f"{self._channel}:{origin}",
            json.dumps(
                {"kind": "ack", "correlation": correlation, "accepted": accepted}
            ),
        )

    def _wake_pending(self) -> None:
        """Answer every waiting forward with False (not delivered)."""
        for future in self._pending.values():
            if not future.done():
                future.set_result(False)

    async def stop(self) -> None:
        """Release subscriptions and wake all waiters during process shutdown."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._wake_pending()
        await self._pubsub.aclose()
        await self._redis.aclose()
