"""Execution-worker delivery loop; queue state and leases stay in the database."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from collections.abc import Coroutine, Sequence
from typing import Protocol

import structlog

from apps.notifications.proxy import PushProxyClient, PushSender
from apps.notifications.services.activities import ActivityDelivery
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.outbox import NotificationOutbox

log = structlog.get_logger(__name__)
REPAIR_SECONDS = 60
#: Deliveries under way at once, so that one hanging request holds up no other.
MAX_CONCURRENT = 8


class DeliveryService(Protocol):
    """Delivers what is due (``NotificationDelivery``, ``ActivityDelivery``)."""

    async def next_attempt(self) -> Coroutine[None, None, None] | None:
        """Claim the next due delivery and return its attempt, if any is due."""
        ...


class NotificationWorker:
    """Process durable jobs without extending the agent's tool or streaming loop."""

    def __init__(
        self,
        *,
        outbox: NotificationOutbox | None = None,
        proxy: PushSender | None = None,
        deliveries: Sequence[DeliveryService] = (),
    ) -> None:
        self.outbox = outbox
        self.proxy = proxy
        self.deliveries = deliveries
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start exactly once alongside the existing execution scheduler."""
        if self._task is not None:
            return
        outbox = self.outbox or NotificationOutbox()
        self.proxy = self.proxy or PushProxyClient()
        deliveries = self.deliveries or (
            NotificationDelivery(self.proxy),
            ActivityDelivery(self.proxy),
        )
        self._task = asyncio.create_task(
            self._run(outbox, deliveries), name="mobile-notifications"
        )

    async def stop(self) -> None:
        """Cancel safely; claimed jobs become eligible again after their lease."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self.proxy:
            await self.proxy.close()
            self.proxy = None  # A closed client does not reopen.

    @classmethod
    async def _run(
        cls, outbox: NotificationOutbox, deliveries: Sequence[DeliveryService]
    ) -> None:
        # The first pass repairs: time.monotonic() counts from the host's
        # boot, so a start value of 0 skipped it for the first minute after a
        # boot.
        last_repair = -math.inf
        attempts: set[asyncio.Task[None]] = set()
        try:
            while True:
                try:
                    if time.monotonic() - last_repair >= REPAIR_SECONDS:
                        await outbox.repair()
                        last_repair = time.monotonic()
                    began = await cls._begin(deliveries, attempts)
                    await asyncio.sleep(0 if began else 1)
                except Exception:
                    # Loop boundary: the worker runs on; an exception text may
                    # carry plaintext, so secret_safe keeps its types and
                    # frames only.
                    log.exception(
                        "mobile_notification_worker_iteration_failed",
                        secret_safe=True,
                    )
                    await asyncio.sleep(5)
        finally:
            for attempt in attempts:
                attempt.cancel()
            await asyncio.gather(*attempts, return_exceptions=True)

    @staticmethod
    async def _begin(
        deliveries: Sequence[DeliveryService], attempts: set[asyncio.Task[None]]
    ) -> bool:
        """Begin one due attempt of each service; False when none is due."""
        began = False
        for delivery in deliveries:
            if len(attempts) >= MAX_CONCURRENT:
                await asyncio.wait(attempts, return_when=asyncio.FIRST_COMPLETED)
            due = await delivery.next_attempt()
            if due is not None:
                attempt = asyncio.create_task(due)
                attempts.add(attempt)
                attempt.add_done_callback(attempts.discard)
                attempt.add_done_callback(_log_failure)
                began = True
        return began


def _log_failure(attempt: asyncio.Task[None]) -> None:
    """Log an attempt that could not even settle; its lease brings it back."""
    if not attempt.cancelled() and (failure := attempt.exception()):
        log.error(
            "mobile_notification_attempt_failed", exc_info=failure, secret_safe=True
        )
