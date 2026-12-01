"""Send due outbox deliveries through the push proxy, end-to-end encrypted.

Every attempt re-reads the device and rechecks the user's password, membership,
ownership and preferences first, so queued work never outlives a revoked grant.
"""

from __future__ import annotations

import uuid
from datetime import datetime

import structlog
from asgiref.sync import sync_to_async
from cryptography.fernet import InvalidToken
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.harness.sessions.activity import (
    AssistantActivity,
    ConversationActivity,
    ConversationActivityService,
)
from apps.organizations.services import OrganizationService
from common.utils import decrypt_value

from . import messages
from .configuration import get_push_settings
from .encryption import ACTIVITY_PADDED_SIZE, ALERT_PADDED_SIZE, encrypt
from .models import MobileDevice, PushDelivery
from .policy import (
    ACTIVITY_STALE_SECONDS,
    CLAIM_LEASE,
    DELIVERY_LIFETIME,
    MAX_ATTEMPTS,
    registration_auth_hash,
    registration_cutoff,
    retry_delay,
)
from .proxy import DeliveryResult, ProxyMessage, PushProxyClient
from .repositories import NotificationRepository

log = structlog.get_logger(__name__)
DELIVERY_SECONDS = int(DELIVERY_LIFETIME.total_seconds())


class NotificationDelivery:
    """Attempt one leased delivery at a time with bounded retries and age."""

    def __init__(
        self,
        proxy: PushProxyClient,
        *,
        repository: type[NotificationRepository] | None = None,
        activity: ConversationActivityService | None = None,
        organizations: OrganizationService | None = None,
    ) -> None:
        self.proxy = proxy
        self.repo = repository or NotificationRepository
        self.activity = activity or ConversationActivityService()
        self.organizations = organizations or OrganizationService()

    async def process_one(self) -> bool:
        """Claim, attempt and settle one due delivery; False when none is due."""
        job = await sync_to_async(self.repo.claim)(CLAIM_LEASE)
        if job is None:
            return False
        now = timezone.now()
        expires_at = job.created_at + DELIVERY_LIFETIME
        if expires_at <= now:
            await sync_to_async(self.repo.settle)(job, "expired", "delivery_expired")
            return True
        ttl = int((expires_at - now).total_seconds())
        try:
            result = await self.deliver(job, ttl=ttl)
        except (ValueError, InvalidToken):
            # Malformed stored keys or a message larger than its padded size.
            result = DeliveryResult("failed", "invalid_destination")
        except Exception as exc:
            # Never log handles, keys or plaintext; the delivery ID is enough.
            log.error(
                "mobile_push_delivery_failed",
                delivery_id=str(job.id),
                error_type=type(exc).__name__,
            )
            result = DeliveryResult("retry", "delivery_failed")
        await self._settle(job, result, expires_at)
        return True

    async def _settle(
        self, job: PushDelivery, result: DeliveryResult, expires_at: datetime
    ) -> None:
        if result.status != "retry":
            status = "sent" if result.status == "sent" else "failed"
            await sync_to_async(self.repo.settle)(job, status, result.code)
            return
        delay = retry_delay(job.attempts, result.retry_after)
        if job.attempts >= MAX_ATTEMPTS:
            await sync_to_async(self.repo.settle)(job, "failed", result.code)
        elif timezone.now().timestamp() + delay >= expires_at.timestamp():
            # The next attempt would arrive too late; give up now.
            await sync_to_async(self.repo.settle)(job, "expired", result.code)
        else:
            await sync_to_async(self.repo.settle)(job, "pending", result.code, delay)

    async def deliver(
        self, job: PushDelivery, *, ttl: int = DELIVERY_SECONDS
    ) -> DeliveryResult:
        """Revalidate authorization and preferences immediately before proxy I/O.

        *ttl* is how long the provider may hold the message for the device.
        """
        device = await sync_to_async(self.repo.current_device)(job.device_id)
        if device is None:
            return DeliveryResult("failed", "registration_revoked")
        if not constant_time_compare(
            device.auth_hash, registration_auth_hash(device.user)
        ):
            # The password changed: the phone may be lost. Its app registers
            # again after the next sign-in.
            await sync_to_async(self.repo.remove)(device)
            return DeliveryResult("failed", "registration_revoked")
        if not await sync_to_async(self._is_authorized)(device):
            return DeliveryResult("failed", "registration_expired")
        if str(device.organization_id) != job.payload.get("organization_id"):
            return DeliveryResult("failed", "organization_changed")
        source = None
        if job.payload.get("session_id"):
            source = await sync_to_async(self.activity.source)(
                uuid.UUID(job.payload["session_id"])
            )
            if (
                source is None
                or source[0].workspace_owner_id != device.user_id
                or source[0].organization_id != device.organization_id
            ):
                return DeliveryResult("failed", "conversation_unavailable")
        if not get_push_settings().enabled:
            return DeliveryResult("failed", "proxy_disabled")
        if not device.encryption_key or not device.encrypted_auth_secret:
            return DeliveryResult("failed", "encryption_key_missing")
        if job.kind == "activity":
            return await self._deliver_activity(job, device, source, ttl)
        return await self._deliver_alert(
            job, device, source[0] if source else None, ttl
        )

    def _is_authorized(self, device: MobileDevice) -> bool:
        """Require a live registration and current active organization membership."""
        return (
            self.repo.device_exists(device.id)
            and device.last_seen_at >= registration_cutoff()
            and self.organizations.get_active_membership(
                device.user_id, device.organization_id
            )
            is not None
        )

    async def _deliver_alert(
        self,
        job: PushDelivery,
        device: MobileDevice,
        session: ConversationActivity | None,
        ttl: int,
    ) -> DeliveryResult:
        if not device.notifications_enabled or not device.encrypted_push_handle:
            return DeliveryResult("failed", "notifications_disabled")
        phase = job.payload["phase"]
        # Suppress a gate that was answered on another device before delivery.
        if phase in messages.ATTENTION_PHASES and (
            session is None
            or session.status != "busy"
            or not await sync_to_async(self.activity.pending_gate)(
                job.payload["request_id"],
                phase,
                device.organization_id,
                job.payload["workspace_id"],
            )
        ):
            return DeliveryResult("failed", "attention_resolved")
        collapse_id = messages.collapse_id(job.event_key)
        plaintext = messages.alert(device, job.payload, collapse_id)
        result = await self.proxy.send(
            ProxyMessage(
                handle=decrypt_value(device.encrypted_push_handle),
                type="alert",
                payload=self._seal(device, plaintext, ALERT_PADDED_SIZE),
                ttl=ttl,
                collapse_id=collapse_id,
            )
        )
        if result.status == "invalid":
            await sync_to_async(self.repo.clear_push_handle)(
                device.id, device.encrypted_push_handle
            )
        return result

    async def _deliver_activity(
        self,
        job: PushDelivery,
        device: MobileDevice,
        source: tuple[ConversationActivity, AssistantActivity | None] | None,
        ttl: int,
    ) -> DeliveryResult:
        if not device.live_activities_enabled or not device.encrypted_activity_handle:
            return DeliveryResult("failed", "activity_disabled")
        rows = await sync_to_async(self.activity.active_rows)(
            device.organization_id, device.user_id
        )
        ending = not rows
        snapshot = messages.activity_snapshot(
            device, rows, self._outcome(job, source) if ending else None
        )
        now = int(timezone.now().timestamp())
        result = await self.proxy.send(
            ProxyMessage(
                handle=decrypt_value(device.encrypted_activity_handle),
                type="activity_end" if ending else "activity_update",
                payload=self._seal(device, snapshot, ACTIVITY_PADDED_SIZE),
                ttl=ttl,
                timestamp=now,
                stale_date=now + ACTIVITY_STALE_SECONDS,
                dismissal_date=now if ending else None,
            )
        )
        if result.status == "invalid" or ending and result.status == "sent":
            await sync_to_async(self.repo.clear_activity)(
                device.id, device.encrypted_activity_handle
            )
        return result

    @staticmethod
    def _outcome(
        job: PushDelivery,
        source: tuple[ConversationActivity, AssistantActivity | None] | None,
    ) -> dict[str, str] | None:
        """The row an ending Live Activity shows: how the job's run ended now.

        A job enqueued while the run was still going (running, a gate, its
        resolution) can be delivered after the run ended; its frozen row
        would show the wrong outcome.
        """
        if source is not None:
            session, message = source
            if message is not None and message.completed_at is not None:
                return messages.activity_row(session, message.phase)
        return job.payload.get("row")

    @staticmethod
    def _seal(device: MobileDevice, plaintext: dict, padded_size: int) -> str:
        """Encrypt for this installation only; the proxy relays ciphertext."""
        return encrypt(
            messages.encode(plaintext),
            receiver_key=device.encryption_key,
            auth_secret=decrypt_value(device.encrypted_auth_secret),
            padded_size=padded_size,
        )
