"""Wake-ups between the backend processes: "read the database again now".

The database holds all state. A signal is only a name, published after the
commit it announces, so a loop or request that waits for a row need not poll
it many times a second. A waiter registers before it reads and still reads
again after its own timeout: a lost signal, or no Redis at all, delays it and
never makes it wrong.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
import uuid
from collections.abc import Generator
from dataclasses import dataclass

import structlog
from django.conf import settings as django_settings
from redis import Redis
from redis.asyncio import Redis as AsyncRedis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry

log = structlog.get_logger(__name__)

#: How long a publisher may block its thread per attempt when Redis hangs.
PUBLISH_TIMEOUT_SECONDS = 1.0
#: Pause before subscribing again after Redis went away.
RECONNECT_SECONDS = 1.0


class Wake:
    """What one waiter waits on; a signal that arrives while it works is kept."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    def set(self) -> None:
        """Wake the waiter; call it on the waiter's event loop."""
        self._event.set()

    async def wait(self, seconds: float) -> None:
        """Return at the next signal, or after *seconds* without one."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._event.wait(), seconds)
        self._event.clear()


@dataclass(frozen=True)
class _Listener:
    wake: Wake
    loop: asyncio.AbstractEventLoop


class WakeSignals:
    """Signals to the waiters of this process and, through Redis, of the others.

    Without a *redis_url* they stay in this process.
    """

    def __init__(
        self, redis_url: str | None, *, channel: str = "opencuria:wake"
    ) -> None:
        self._redis_url = redis_url
        self._channel = channel
        self._origin = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._listeners: dict[str, set[_Listener]] = {}
        self._subscription: asyncio.Task[None] | None = None
        self._publisher = (
            None
            if redis_url is None
            else Redis.from_url(
                redis_url,
                socket_timeout=PUBLISH_TIMEOUT_SECONDS,
                socket_connect_timeout=PUBLISH_TIMEOUT_SECONDS,
                # Once more, for a pooled connection that Redis closed.
                retry=Retry(NoBackoff(), 1),
            )
        )

    def notify(self, name: str) -> None:
        """Wake every waiter of *name*; call it after the commit, in any thread."""
        self._wake(name)
        if self._publisher is None:
            return
        try:
            self._publisher.publish(self._channel, f"{self._origin} {name}")
        except RedisError as exc:
            log.warning("wake_signal_not_published", error=type(exc).__name__)

    @contextlib.contextmanager
    def listen(self, name: str, wake: Wake) -> Generator[None]:
        """Set *wake* at every signal *name*; read the state after entering.

        The subscription may still be on its way: once it is there (again),
        every waiter wakes and sees what happened before it.
        """
        listener = _Listener(wake, asyncio.get_running_loop())
        with self._lock:
            self._listeners.setdefault(name, set()).add(listener)
        try:
            self._subscribe(listener.loop)
            yield
        finally:
            with self._lock:
                waiting = self._listeners[name]
                waiting.discard(listener)
                if not waiting:
                    del self._listeners[name]

    async def close(self) -> None:
        """End the subscription and close the connections to Redis."""
        task, self._subscription = self._subscription, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self._publisher is not None:
            self._publisher.close()

    def _wake(self, name: str | None = None) -> None:
        """Wake the waiters of *name* (of every name without one)."""
        with self._lock:
            names = list(self._listeners) if name is None else [name]
            listeners = [
                listener for key in names for listener in self._listeners.get(key, ())
            ]
        for listener in listeners:
            # A waiter may leave, and its loop close, at any time.
            with contextlib.suppress(RuntimeError):
                listener.loop.call_soon_threadsafe(listener.wake.set)

    def _subscribe(self, loop: asyncio.AbstractEventLoop) -> None:
        """Run this process's one subscription from its first waiter on."""
        task = self._subscription
        if self._redis_url is None or (task is not None and not task.done()):
            return
        self._subscription = loop.create_task(
            self._receive(self._redis_url),
            name="wake-signals",
            # It outlives the request that happened to need it first.
            context=contextvars.Context(),
        )

    async def _receive(self, redis_url: str) -> None:
        while True:
            try:
                async with (
                    AsyncRedis.from_url(redis_url, decode_responses=True) as redis,
                    redis.pubsub() as pubsub,
                ):
                    await pubsub.subscribe(self._channel)
                    async for message in pubsub.listen():
                        if message["type"] == "subscribe":
                            self._wake()
                            continue
                        origin, _, name = str(message["data"]).partition(" ")
                        if origin != self._origin:
                            self._wake(name)
            except RedisError as exc:
                log.warning("wake_signals_reconnecting", error=type(exc).__name__)
            await asyncio.sleep(RECONNECT_SECONDS)


@dataclass
class _SignalsHolder:
    """The wake signals of this process, created on first use."""

    signals: WakeSignals | None = None


_holder = _SignalsHolder()


def wake_signals() -> WakeSignals:
    """Return the signals of this process (``SOCKETIO_REDIS_URL``)."""
    if _holder.signals is None:
        _holder.signals = WakeSignals(django_settings.SOCKETIO_REDIS_URL)
    return _holder.signals
