"""Independent durable delivery worker; Redis is transport only."""

import asyncio
import contextlib
import signal

import socketio
import structlog
from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from redis.asyncio import Redis
from typing_extensions import override

from apps.runners.services.recovery import RecoveryService
from common.realtime import SOCKETIO_REDIS_CHANNEL
from common.systemd import notify_systemd

logger = structlog.get_logger(__name__)


async def _pause(stopped: asyncio.Event, seconds: float) -> None:
    """Wait until the next tick is due or the worker is told to stop."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(seconds):
            await stopped.wait()


class Command(BaseCommand):
    """Deliver and reconcile durable lifecycle commands next to the ASGI app."""

    help = "Recover durable runner lifecycle commands (run alongside ASGI)"

    @override
    def handle(self, *args: object, **options: object) -> None:
        """Run the independent recovery loop until shutdown."""
        asyncio.run(self.run())

    async def run(self) -> None:
        """Isolate whole-tick failures and back off without abandoning intents.

        Commands reach the runners through the Socket.IO server of the API
        process, so the worker publishes on the same Redis channel. A signal ends
        the loop after the current tick.
        """
        redis_url: str | None = settings.SOCKETIO_REDIS_URL
        if redis_url is None:
            raise CommandError(
                "SOCKETIO_REDIS_URL is not set: the lifecycle worker reaches "
                "the runners only through the API server's Redis channel"
            )
        manager = socketio.AsyncRedisManager(
            redis_url,
            channel=SOCKETIO_REDIS_CHANNEL,
            write_only=True,
        )
        service = RecoveryService()
        stopped = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            # As PID 1 of its container Python would ignore SIGTERM otherwise.
            loop.add_signal_handler(signum, stopped.set)
        failures = 0
        ready = False
        logger.info("lifecycle_worker_started")
        async with Redis.from_url(
            redis_url, socket_connect_timeout=5, socket_timeout=5
        ) as broker:
            while not stopped.is_set():
                try:
                    # Redis delivery must work even when there are no due rows.
                    await broker.ping()
                    await sync_to_async(close_old_connections)()
                    await service.tick(manager)
                    failures = 0
                    notification = (
                        "WATCHDOG=1\nSTATUS=Lifecycle recovery tick succeeded"
                    )
                    if not ready:
                        notification = "READY=1\n" + notification
                        ready = True
                        logger.info("lifecycle_worker_ready")
                    notify_systemd(notification)
                except Exception:
                    failures += 1
                    logger.exception(
                        "lifecycle_worker_tick_failed",
                        failures=failures,
                        secret_safe=True,
                    )
                    # Failures do not renew the watchdog: a stuck delivery loop must
                    # be restarted even when its Python process is still alive.
                    notify_systemd(
                        f"STATUS=Lifecycle recovery tick failed ({failures})"
                    )
                await _pause(stopped, min(60, 2 ** min(failures + 1, 6)))
        logger.info("lifecycle_worker_stopped")
