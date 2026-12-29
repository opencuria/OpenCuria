"""The Socket.IO events the backend processes share through Redis.

An event reaches a client through the API process it is connected to, whichever
process emits it; the answer to a call returns the same way. An event published
while that process does not listen is lost. python-socketio's own Redis manager
hides this and pauses up to a minute before it listens again; this one returns
within a second or two and says so, and Redis never holds up an emitter.

The messages are python-socketio's, so processes of other releases and its own
managers understand them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator, Callable
from typing import Any

import structlog
from redis.exceptions import RedisError
from socketio.async_pubsub_manager import AsyncPubSubManager
from typing_extensions import override

from common.redis_pubsub import RECONNECT_DELAY, pubsub_redis

log = structlog.get_logger(__name__)

#: Longest an emitter waits for Redis; the event is lost after that.
PUBLISH_TIMEOUT = 5.0


class RedisEventManager(AsyncPubSubManager):
    """Client manager of one process that shares its events through Redis."""

    name = "redis-events"

    def __init__(
        self, redis_url: str, *, channel: str, missed: Callable[[], None]
    ) -> None:
        """Share events on *channel*.

        *missed* is called on the event loop whenever this process listens
        (again): it may have missed what was published before.
        """
        super().__init__(channel=channel)
        self._redis = pubsub_redis(redis_url)
        self._missed = missed

    @override
    async def _publish(self, data: dict[str, Any]) -> None:
        """Send a message to the other processes, best effort."""
        try:
            async with asyncio.timeout(PUBLISH_TIMEOUT):
                await self._redis.publish(self.channel, json.dumps(data))
        except (TimeoutError, RedisError) as exc:
            log.warning(
                "socketio_event_not_published",
                method=data.get("method"),
                error=type(exc).__name__,
            )

    @override
    async def _listen(self) -> AsyncGenerator[str]:
        """Yield the messages of the other processes, for good."""
        while True:
            pubsub = self._redis.pubsub()
            try:
                await pubsub.subscribe(self.channel)
                # redis-py opens a broken connection again by itself; every new
                # subscription is confirmed by a message of its own.
                async for message in pubsub.listen():
                    if message["type"] == "message":
                        yield str(message["data"])
                    elif message["type"] == "subscribe":
                        self._missed()
            except RedisError as exc:
                log.warning("socketio_events_reconnecting", error=type(exc).__name__)
            finally:
                await pubsub.aclose()
            await asyncio.sleep(RECONNECT_DELAY)
