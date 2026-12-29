"""Delivery of scheduled chat messages by the scheduled-work scheduler.

The harness owns what a scheduled message is and how it is sent; this module
owns *when*: it fences due messages, resumes their workspace like a scheduled
task does, and records every outcome on the message.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.runs.final_writes import commit_durably
from apps.harness.scheduled_messages.service import (
    INTERRUPTED_ERROR,
    HarnessDelivery,
    ScheduledMessageService,
)
from apps.scheduled_tasks.services.launcher import MISSED_AFTER, ScheduledRunLauncher
from common.exceptions import ConflictError, ServiceError

log = structlog.get_logger(__name__)

MISSED_ERROR = "Not sent at the scheduled time because the server was unavailable."

ClaimFn = Callable[[HarnessScheduledMessage], None]


class ScheduledMessages(Protocol):
    """The harness's scheduled-message service."""

    def claim_due(self, now: datetime | None = None) -> list[HarnessScheduledMessage]:
        """Fence the messages whose send time has come."""
        ...

    async def deliver(
        self, message: HarnessScheduledMessage, *, harness: HarnessDelivery
    ) -> None:
        """Send *message* as if its author typed it now."""
        ...

    async def complete(self, message: HarnessScheduledMessage) -> None:
        """Forget a delivered message."""
        ...

    async def fail(self, message: HarnessScheduledMessage, error: str) -> None:
        """Keep an undelivered message with its reason."""
        ...

    async def give_back(self, message: HarnessScheduledMessage) -> None:
        """Let a message wait again whose delivery did not begin."""
        ...

    async def recover_stale(self, now: datetime | None = None) -> int:
        """Fail deliveries whose owner stopped before settling them."""
        ...

    async def publish(self, session_id: uuid.UUID) -> None:
        """Send the session's current list to its workspace."""
        ...

    @staticmethod
    def delivery_error(exc: BaseException) -> str:
        """Return the user-facing reason recorded for a failed delivery."""
        ...


class ScheduledMessageDispatcher:
    """Send due chat messages, resuming their workspace first."""

    def __init__(
        self,
        launcher: ScheduledRunLauncher,
        *,
        messages: ScheduledMessages | None = None,
        missed_after: timedelta = MISSED_AFTER,
    ) -> None:
        self.launcher = launcher
        self.messages: ScheduledMessages = messages or ScheduledMessageService()
        self.missed_after = missed_after

    async def dispatch_due(
        self, *, now: datetime | None = None, on_claim: ClaimFn | None = None
    ) -> None:
        """Fence due messages and deliver them (or hand them to *on_claim*)."""
        current = now or timezone.now()
        await self.messages.recover_stale(now=current)

        def hand_over(due: list[HarnessScheduledMessage]) -> None:
            if on_claim is not None:
                for message in due:
                    on_claim(message)

        # Nobody else delivers what is fenced: a stop meanwhile must not lose it.
        due = await commit_durably(
            sync_to_async(self.messages.claim_due)(current), hand_over
        )
        if on_claim is None:
            for message in due:
                await self.deliver(message, now=current)

    async def deliver(
        self, message: HarnessScheduledMessage, *, now: datetime | None = None
    ) -> None:
        """Deliver one fenced message; a failure stays visible with its reason."""
        current = now or timezone.now()
        begun = False
        try:
            await self.messages.publish(message.session_id)
            if current - message.send_at > self.missed_after:
                await self.messages.fail(message, MISSED_ERROR)
                return
            session = message.session
            try:
                skip = await self.launcher.admission.prepare_workspace(
                    workspace_id=session.workspace_id,
                    owner_id=message.created_by_id,
                    organization_id=session.organization_id,
                )
            except ConflictError as exc:
                skip = await self.launcher.admission.classify_workspace_conflict(
                    session.workspace_id, exc
                )
            if skip is not None:
                await self.messages.fail(message, skip.error)
                return
            begun = True
            await self.messages.deliver(
                message, harness=self.launcher.harness_service()
            )
        except asyncio.CancelledError:
            await asyncio.shield(
                self.messages.fail(message, INTERRUPTED_ERROR)
                if begun
                else self.messages.give_back(message)
            )
            raise
        except Exception as exc:
            # Refusals (no provider, workspace busy, …) are recorded on the
            # message; only unexpected failures need a traceback.
            if not isinstance(exc, (ServiceError, ValueError)):
                log.exception(
                    "scheduled_message_delivery_failed",
                    scheduled_message_id=str(message.id),
                    session_id=str(message.session_id),
                    secret_safe=True,
                )
            await self.messages.fail(message, self.messages.delivery_error(exc))
            return
        await self.messages.complete(message)
        try:
            lifecycle = self.launcher.runner_service().workspace_lifecycle
            await lifecycle.touch_workspace_activity(message.session.workspace_id)
        except Exception:
            log.exception(
                "scheduled_message_workspace_activity_touch_failed",
                scheduled_message_id=str(message.id),
                secret_safe=True,
            )
