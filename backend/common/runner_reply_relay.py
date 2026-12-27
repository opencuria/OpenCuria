"""Runner replies and connection changes shared by the backend processes.

A runner is connected to one API process; the requests and streams it answers
may belong to any other (execution workers, the next release's API). The API
process authenticates the runner and hands each reply to the process its id
names. Payloads (including file and stream chunks) stay on Redis pub/sub; only
run commands, never RPC data, belong in the durable execution queue.

Pub/sub keeps nothing: a message is lost whenever its receiver is not
subscribed. Nothing here relies on one arriving. A sender learns whether the
owner took its reply, and a process learns when it may have missed something.

The messages also travel between processes of different releases: within a major
version only add to them, and ignore what is unknown.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import structlog
from pydantic import JsonValue, TypeAdapter, ValidationError
from redis.exceptions import RedisError

from common.correlation_ids import PROCESS_ID, owning_process
from common.redis_pubsub import RECONNECT_DELAY, pubsub_redis

log = structlog.get_logger(__name__)

#: A runner reply payload (a JSON object).
ReplyData = dict[str, JsonValue]

#: Longest a reply waits for its owner's answer. Above the time an owner holds
#: accepted output back for its consumer (10 s), below the runner's ack timeout.
ANSWER_TIMEOUT = 13.0
_ENVELOPE = TypeAdapter[ReplyData](ReplyData)


class ReplyDelivery(enum.Enum):
    """What became of a runner's reply."""

    #: Its owner has it (or already had it).
    ACCEPTED = "accepted"
    #: Its owner could not take it now or be asked; it stays with the runner.
    RETRY = "retry"
    #: Its owner says that nobody waits for it any more.
    CLOSED = "closed"


@dataclass(frozen=True)
class ReplyRouting:
    """What one process does with what it hears about runners."""

    #: The reply events it relays.
    events: frozenset[str]
    #: Hands a reply of this process to its consumer; returns when the runner
    #: may send the next one.
    dispatch: Callable[[str, ReplyData, str], Awaitable[ReplyDelivery]]
    #: A runner connected or disconnected (its id).
    runner_changed: Callable[[str], None]
    #: Messages to runners or their replies may be lost: what is open has to be
    #: repeated.
    interrupted: Callable[[], None]


class RunnerReplyRelay:
    """A process peer with explicit routing dependencies and bounded waits."""

    def __init__(
        self,
        redis_url: str,
        routing: ReplyRouting,
        *,
        channel: str = "opencuria:runner-replies",
        process_id: str = PROCESS_ID,
        timeout: float = ANSWER_TIMEOUT,
    ) -> None:
        self._redis = pubsub_redis(redis_url)
        self._routing = routing
        self._channel = channel
        self._process_id = process_id
        self._inbox = self._inbox_of(process_id)
        self._timeout = timeout
        self._pubsub = self._redis.pubsub()
        self._task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[ReplyDelivery]] = {}
        self._dispatches: set[asyncio.Task[None]] = set()
        self._closed = False

    def _inbox_of(self, process_id: str) -> str:
        return f"{self._channel}:{process_id}"

    async def start(self) -> None:
        """Subscribe before accepting commands, so the first reply cannot race."""
        if self._task is not None:
            return
        if self._closed:
            raise RuntimeError("A stopped runner reply relay cannot be restarted")
        await self._redis.ping()
        await self._pubsub.subscribe(self._channel, self._inbox)
        for _ in range(2):
            message = await self._pubsub.get_message(
                ignore_subscribe_messages=False, timeout=self._timeout
            )
            if message is None or message.get("type") != "subscribe":
                raise RuntimeError("Runner reply subscription was not acknowledged")
        self._task = asyncio.create_task(self._listen(), name="runner-reply-relay")

    async def forward(
        self, event: str, data: ReplyData, runner_id: str
    ) -> ReplyDelivery:
        """Hand an authenticated reply to the process it belongs to."""
        owner = owning_process(data)
        if not owner:
            return ReplyDelivery.CLOSED
        if self._task is None or self._closed:
            return ReplyDelivery.RETRY
        correlation = uuid.uuid4().hex
        answer: asyncio.Future[ReplyDelivery]
        answer = asyncio.get_running_loop().create_future()
        self._pending[correlation] = answer
        envelope: ReplyData = {
            "kind": "reply",
            "origin": self._process_id,
            "correlation": correlation,
            "runner_id": runner_id,
            "event": event,
            "data": data,
        }
        try:
            async with asyncio.timeout(self._timeout):
                if not await self._publish(self._inbox_of(owner), envelope):
                    # The process ended, or its subscription is down right now.
                    log.info("runner_reply_owner_unreachable", reply_event=event)
                    return ReplyDelivery.RETRY
                return await answer
        except (TimeoutError, RedisError):
            log.warning("runner_reply_relay_unavailable", reply_event=event)
            return ReplyDelivery.RETRY
        finally:
            self._pending.pop(correlation, None)

    async def announce_runner(self, runner_id: str) -> None:
        """Tell the other processes that a runner connected or disconnected."""
        await self._announce("runner_changed", {"runner_id": runner_id})

    async def announce_loss(self) -> None:
        """Tell the other processes that messages to runners may be lost here."""
        await self._announce("messages_lost", {})

    async def _announce(self, kind: str, details: ReplyData) -> None:
        if self._task is None or self._closed:
            return
        envelope: ReplyData = {"kind": kind, "origin": self._process_id, **details}
        try:
            async with asyncio.timeout(self._timeout):
                await self._publish(self._channel, envelope)
        except (TimeoutError, RedisError):
            # They look for themselves every few seconds as well.
            log.warning("runner_news_not_announced", kind=kind, **details)

    async def _publish(self, channel: str, envelope: ReplyData) -> int:
        """Publish a message; return how many processes received it."""
        return int(await self._redis.publish(channel, json.dumps(envelope)))

    async def _listen(self) -> None:
        while not self._closed:
            try:
                async for message in self._pubsub.listen():
                    self._handle(message)
            except asyncio.CancelledError:
                raise
            except RedisError as exc:
                # The next read opens the connection and both subscriptions again.
                log.warning("runner_reply_relay_reconnecting", error=type(exc).__name__)
            except Exception:
                # Loop boundary: nothing ends the relay but its stop.
                log.exception("runner_reply_relay_failed", secret_safe=True)
            self._wake_pending()
            await asyncio.sleep(RECONNECT_DELAY)

    def _handle(self, message: dict[str, object]) -> None:
        """Receive one pub/sub message; a bad envelope never stops the relay."""
        data = message.get("data")
        if message.get("type") == "subscribe" and message.get("channel") == self._inbox:
            # The first subscription was confirmed in start(): this is another.
            log.warning("runner_reply_relay_reconnected")
            self._wake_pending()
            self._routing.interrupted()
            return
        if message.get("type") != "message" or not isinstance(data, str):
            return
        try:
            envelope = _ENVELOPE.validate_json(data)
        except ValidationError:
            log.warning("runner_reply_relay_invalid_envelope")
            return
        self._receive(envelope)

    def _receive(self, fields: ReplyData) -> None:
        kind = fields.get("kind")
        if kind == "answer":
            self._settle(fields)
            return
        origin = fields.get("origin")
        if not isinstance(origin, str) or origin == self._process_id:
            return
        if kind == "messages_lost":
            self._routing.interrupted()
            return
        runner_id = fields.get("runner_id")
        if not isinstance(runner_id, str) or not runner_id:
            return
        if kind == "runner_changed":
            self._routing.runner_changed(runner_id)
        elif kind == "reply":
            # Reading goes on meanwhile: Redis drops a subscriber that lags. The
            # runner bounds what is under way (one chunk of each stream).
            task = asyncio.create_task(self._answer(origin, runner_id, fields))
            self._dispatches.add(task)
            task.add_done_callback(self._dispatches.discard)

    def _settle(self, fields: ReplyData) -> None:
        """Give a forwarded reply the answer of its owner."""
        waiting = self._pending.get(str(fields.get("correlation", "")))
        if waiting is None or waiting.done():
            return
        try:
            delivery = ReplyDelivery(fields.get("delivery"))
        except ValueError:
            delivery = ReplyDelivery.RETRY
        waiting.set_result(delivery)

    async def _answer(self, origin: str, runner_id: str, fields: ReplyData) -> None:
        """Dispatch a reply forwarded to this process; tell *origin* the outcome."""
        event, data = fields.get("event"), fields.get("data")
        delivery = ReplyDelivery.RETRY
        try:
            if (
                isinstance(event, str)
                and event in self._routing.events
                and isinstance(data, dict)
                and owning_process(data) == self._process_id
            ):
                delivery = await self._routing.dispatch(event, data, runner_id)
        except Exception:
            # Task boundary: a failing local consumer must not end the relay.
            log.exception("runner_reply_relay_delivery_failed", secret_safe=True)
        try:
            async with asyncio.timeout(self._timeout):
                await self._publish(
                    self._inbox_of(origin),
                    {
                        "kind": "answer",
                        "correlation": fields.get("correlation"),
                        "delivery": delivery.value,
                    },
                )
        except (TimeoutError, RedisError):
            # The runner sends it again; its owner knows what it already has.
            log.warning("runner_reply_not_answered")

    def _wake_pending(self) -> None:
        """Let every waiting forward go: its answer may have been missed."""
        for future in self._pending.values():
            if not future.done():
                future.set_result(ReplyDelivery.RETRY)

    async def stop(self) -> None:
        """Release subscriptions and wake all waiters during process shutdown."""
        self._closed = True
        tasks = [*self._dispatches]
        if self._task is not None:
            tasks.append(self._task)
            self._task = None
        for task in tasks:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*tasks, return_exceptions=True)
        self._wake_pending()
        await self._pubsub.aclose()
        await self._redis.aclose()
