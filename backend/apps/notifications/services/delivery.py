"""Send due alerts through the push proxy, end-to-end encrypted.

Every attempt re-reads the device and rechecks the user's password, membership,
ownership and preferences first, so queued work never outlives a revoked grant,
and drops an alert the user no longer needs.
"""

from __future__ import annotations

import uuid
from collections.abc import Coroutine
from datetime import datetime

import structlog
from asgiref.sync import sync_to_async
from cryptography.fernet import InvalidToken
from django.utils import timezone

from apps.notifications.encryption import ALERT_PADDED_SIZE
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import ALERT_LIFETIME, CLAIM_LEASE, retry_delay
from apps.notifications.proxy import DeliveryResult, ProxyMessage
from apps.notifications.services import messages
from apps.notifications.services.activity_plan import is_shown
from apps.notifications.services.sender import REVOKED, DeviceSender
from common.utils import decrypt_value

log = structlog.get_logger(__name__)
ALERT_SECONDS = int(ALERT_LIFETIME.total_seconds())


class NotificationDelivery(DeviceSender):
    """Attempt one leased alert at a time until it is sent, moot or too old."""

    async def next_attempt(self) -> Coroutine[None, None, None] | None:
        """Claim the next due alert and return its attempt; None when none is due."""
        job = await sync_to_async(self.repo.claim)(CLAIM_LEASE)
        return None if job is None else self._attempt(job)

    async def _attempt(self, job: PushDelivery) -> None:
        now = timezone.now()
        expires_at = job.due_at + ALERT_LIFETIME
        if expires_at <= now:
            await sync_to_async(self.repo.settle)(job, "expired", "delivery_expired")
            return
        ttl = int((expires_at - now).total_seconds())
        try:
            result = await self.deliver(job, ttl=ttl)
        except (ValueError, InvalidToken):
            # Malformed stored keys or a message larger than its padded size.
            result = DeliveryResult("failed", "invalid_destination")
        except Exception:
            # Job boundary: any failure retries the job. Never log handles,
            # keys or plaintext (an exception text may hold them): secret_safe
            # keeps the exception's types and frames only.
            log.exception(
                "mobile_push_delivery_failed",
                delivery_id=str(job.id),
                secret_safe=True,
            )
            result = DeliveryResult("retry", "delivery_failed")
        await self._settle(job, result, expires_at)

    async def _settle(
        self, job: PushDelivery, result: DeliveryResult, expires_at: datetime
    ) -> None:
        if result.status != "retry":
            status = "sent" if result.status == "sent" else "failed"
            await sync_to_async(self.repo.settle)(job, status, result.code)
            return
        delay = retry_delay(job.attempts, result.retry_after)
        if timezone.now().timestamp() + delay >= expires_at.timestamp():
            # The next attempt would arrive too late; give up now.
            await sync_to_async(self.repo.settle)(job, "expired", result.code)
        else:
            await sync_to_async(self.repo.settle)(job, "pending", result.code, delay)

    async def deliver(
        self, job: PushDelivery, *, ttl: int = ALERT_SECONDS
    ) -> DeliveryResult:
        """Revalidate authorization and preferences immediately before proxy I/O.

        *ttl* is how long the provider may hold the message for the device.
        """
        device = await sync_to_async(self.repo.current_device)(job.device_id)
        if device is None:
            return DeliveryResult("failed", REVOKED)
        if self.renewable_until(device):
            return DeliveryResult("retry", REVOKED)
        moot = (
            await self._not_for_device(job, device)
            or self.unreachable(device)
            or await sync_to_async(self._not_needed)(job, device)
        )
        if moot:
            return DeliveryResult("failed", moot)
        collapse_id = messages.collapse_id(device.id, str(job.payload["session_id"]))
        plaintext = messages.alert(device, job.payload, collapse_id)
        result = await self.proxy.send(
            ProxyMessage(
                handle=decrypt_value(device.encrypted_push_handle),
                type="alert",
                payload=self.seal(device, plaintext, ALERT_PADDED_SIZE),
                ttl=ttl,
                collapse_id=collapse_id,
            )
        )
        if result.status == "invalid":
            await sync_to_async(self.repo.clear_push_handle)(
                device.id, device.encrypted_push_handle
            )
        return result

    async def _not_for_device(
        self, job: PushDelivery, device: MobileDevice
    ) -> str | None:
        """Return why the device may not receive the alert, if it may not."""
        refusal = await self.refusal(device)
        if refusal == REVOKED and is_shown(device):
            # Its Live Activity must end first; ActivityDelivery then removes it.
            await sync_to_async(self.repo.request_activity)([device.id], timezone.now())
        elif refusal == REVOKED:
            await sync_to_async(self.repo.remove_revoked)(device)
        if refusal:
            return refusal
        if str(device.organization_id) != job.payload.get("organization_id"):
            return "organization_changed"
        if not device.notifications_enabled or not device.encrypted_push_handle:
            return "notifications_disabled"
        return None

    def _not_needed(self, job: PushDelivery, device: MobileDevice) -> str | None:
        """Return why the user no longer needs the alert, if they do not."""
        source = self.activity.source(uuid.UUID(str(job.payload["session_id"])))
        if (
            source is None
            or source[0].recipient_id != device.user_id
            or source[0].organization_id != device.organization_id
        ):
            return "conversation_unavailable"
        session, latest = source
        phase = str(job.payload["phase"])
        if phase in messages.ATTENTION_PHASES:
            # Answered in another client meanwhile.
            is_pending = session.status == "busy" and self.activity.pending_gate(
                str(job.payload["request_id"]),
                phase,
                device.organization_id,
                str(job.payload["workspace_id"]),
            )
            return None if is_pending else "attention_resolved"
        if latest is None or str(latest.id) != job.payload["message_id"]:
            return "run_continued"
        return "already_read" if latest.is_read else None
