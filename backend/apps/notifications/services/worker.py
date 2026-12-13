"""Execution-worker delivery loop; queue state and leases stay in the database."""

from __future__ import annotations

import asyncio
import contextlib
import math
import time
from typing import Protocol

import structlog

from apps.notifications.policy import HEARTBEAT_SECONDS
from apps.notifications.proxy import PushProxyClient
from apps.notifications.services.delivery import NotificationDelivery
from apps.notifications.services.outbox import NotificationOutbox

log = structlog.get_logger(__name__)
REPAIR_SECONDS = 60


class DeliveryStep(Protocol):
    """Attempts the next due delivery (``NotificationDelivery``)."""

    async def process_one(self) -> bool:
        """Claim, attempt and settle one due delivery; False when none is due."""
        ...


class NotificationWorker:
    """Process durable jobs without extending the agent's tool or streaming loop."""

    def __init__(
        self,
        *,
        outbox: NotificationOutbox | None = None,
        delivery: NotificationDelivery | None = None,
    ) -> None:
        self.outbox = outbox
        self.delivery = delivery
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start exactly once alongside the existing execution scheduler."""
        if self._task is not None:
            return
        self.outbox = self.outbox or NotificationOutbox()
        self.delivery = self.delivery or NotificationDelivery(PushProxyClient())
        self._task = asyncio.create_task(
            self._run(self.outbox, self.delivery), name="mobile-notifications"
        )

    async def stop(self) -> None:
        """Cancel safely; claimed jobs become eligible again after their lease."""
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self.delivery:
            await self.delivery.proxy.close()

    @staticmethod
    async def _run(outbox: NotificationOutbox, delivery: DeliveryStep) -> None:
        # The first pass repairs and beats: time.monotonic() counts from the
        # host's boot, so a start value of 0 skipped both for the first minutes
        # after a boot.
        last_repair = -math.inf
        last_heartbeat = -math.inf
        while True:
            try:
                if time.monotonic() - last_repair >= REPAIR_SECONDS:
                    await outbox.repair()
                    last_repair = time.monotonic()
                if time.monotonic() - last_heartbeat >= HEARTBEAT_SECONDS:
                    await outbox.record_heartbeat()
                    last_heartbeat = time.monotonic()
                worked = await delivery.process_one()
                await asyncio.sleep(0 if worked else 1)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Loop boundary: the worker runs on; an exception text may carry
                # plaintext, so secret_safe keeps its types and frames only.
                log.exception(
                    "mobile_notification_worker_iteration_failed",
                    secret_safe=True,
                )
                await asyncio.sleep(5)
