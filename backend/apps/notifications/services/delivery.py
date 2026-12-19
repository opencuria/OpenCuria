"""Send due outbox deliveries through the push proxy, end-to-end encrypted.

Every attempt re-reads the device and rechecks the user's password, membership,
ownership and preferences first, so queued work never outlives a revoked grant.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

import structlog
from asgiref.sync import sync_to_async
from cryptography.fernet import InvalidToken
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.harness.sessions.activity import (
    ConversationActivity,
    ConversationActivityService,
)
from apps.notifications.configuration import get_push_settings
from apps.notifications.encryption import (
    ACTIVITY_PADDED_SIZE,
    ALERT_PADDED_SIZE,
    encrypt,
)
from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.policy import (
    CLAIM_LEASE,
    DELIVERY_LIFETIME,
    MAX_ATTEMPTS,
    activity_ended,
    activity_expiry,
    registration_auth_hash,
    registration_cutoff,
    retry_delay,
)
from apps.notifications.proxy import (
    DeliveryResult,
    MessageType,
    ProxyMessage,
    PushSender,
)
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services import messages
from apps.notifications.services.messages import JsonObject
from apps.notifications.services.outbox import activity_refresh
from apps.notifications.services.stores import NotificationStores
from apps.organizations.services.organizations import OrganizationService
from common.utils import decrypt_value

log = structlog.get_logger(__name__)
DELIVERY_SECONDS = int(DELIVERY_LIFETIME.total_seconds())


@dataclass(frozen=True)
class _Target:
    """A revalidated device and the conversation its job is about, if any."""

    device: MobileDevice
    session: ConversationActivity | None


@dataclass(frozen=True)
class _ActivityPush:
    """What a Live Activity push does and the encrypted handle it goes to."""

    type: MessageType
    encrypted_handle: str


def _activity_push(device: MobileDevice, snapshot: JsonObject) -> _ActivityPush | None:
    """Update or end the shown activity, or start one while a run is going.

    None when nothing is shown and nothing starts: no run is going, the
    device has no push-to-start token, or a push-to-start is under way.
    """
    shown = device.encrypted_activity_handle
    if shown:
        ending = not snapshot["activities"]
        return _ActivityPush("activity_end" if ending else "activity_update", shown)
    start = device.encrypted_activity_start_handle
    if start and snapshot["activeCount"] and device.activity_started_at is None:
        return _ActivityPush("activity_start", start)
    return None


class NotificationDelivery(NotificationStores):
    """Attempt one leased delivery at a time with bounded retries and age."""

    def __init__(
        self,
        proxy: PushSender,
        *,
        repository: type[NotificationRepository] | None = None,
        activity: ConversationActivityService | None = None,
        organizations: OrganizationService | None = None,
    ) -> None:
        super().__init__(
            repository=repository, activity=activity, organizations=organizations
        )
        self.proxy = proxy

    async def process_one(self) -> bool:
        """Claim, attempt and settle one due delivery; False when none is due."""
        job = await sync_to_async(self.repo.claim)(CLAIM_LEASE)
        if job is None:
            return False
        now = timezone.now()
        expires_at = job.due_at + DELIVERY_LIFETIME
        if expires_at <= now:
            await sync_to_async(self.repo.settle)(job, "expired", "delivery_expired")
            return True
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
        return True

    async def _settle(
        self, job: PushDelivery, result: DeliveryResult, expires_at: datetime
    ) -> None:
        if result.status == "deferred":
            await sync_to_async(self.repo.defer)(job, result.retry_after, result.code)
            return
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
        target = await self._target(job)
        if isinstance(target, DeliveryResult):
            return target
        if job.kind == "activity":
            return await self._deliver_activity(job, target.device, ttl)
        return await self._deliver_alert(job, target.device, target.session, ttl)

    async def _target(self, job: PushDelivery) -> _Target | DeliveryResult:
        """Return the job's device and conversation, or why nothing is sent."""
        device = await sync_to_async(self.repo.current_device)(job.device_id)
        if device is None:
            return DeliveryResult("failed", "registration_revoked")
        refusal = await self._refusal(job, device)
        if refusal is not None:
            return refusal
        session = None
        if job.payload.get("session_id"):
            session = await self._recipient_conversation(job, device)
            if session is None:
                return DeliveryResult("failed", "conversation_unavailable")
        if not get_push_settings().enabled:
            return DeliveryResult("failed", "proxy_disabled")
        if not device.encryption_key or not device.encrypted_auth_secret:
            return DeliveryResult("failed", "encryption_key_missing")
        return _Target(device, session)

    async def _refusal(
        self, job: PushDelivery, device: MobileDevice
    ) -> DeliveryResult | None:
        """Return why the registration may no longer receive *job*, if it may not."""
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
        return None

    async def _recipient_conversation(
        self, job: PushDelivery, device: MobileDevice
    ) -> ConversationActivity | None:
        """Return the job's conversation while the device's user hears about it."""
        source = await sync_to_async(self.activity.source)(
            uuid.UUID(str(job.payload["session_id"]))
        )
        if (
            source is None
            or source[0].recipient_id != device.user_id
            or source[0].organization_id != device.organization_id
        ):
            return None
        return source[0]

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
        phase = str(job.payload["phase"])
        # Suppress a gate that was answered on another device before delivery.
        if phase in messages.ATTENTION_PHASES and (
            session is None
            or session.status != "busy"
            or not await sync_to_async(self.activity.pending_gate)(
                str(job.payload["request_id"]),
                phase,
                device.organization_id,
                str(job.payload["workspace_id"]),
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
        self, job: PushDelivery, device: MobileDevice, ttl: int
    ) -> DeliveryResult:
        """Show the device's current rows on its Live Activity.

        Ending dismisses the activity at once: an ended activity cannot be
        updated, so it stays while checked-off runs remain. iOS ends an
        activity after eight hours; it is forgotten then, so the next run
        starts a new one. One push covers every refresh of the device that is
        due, since it shows the current rows.
        """
        if not device.live_activities_enabled:
            return DeliveryResult("failed", "activity_disabled")
        started_at = device.activity_started_at
        if started_at and activity_ended(started_at):
            shown = device.encrypted_activity_handle
            await sync_to_async(self.repo.clear_activity)(device.id, shown)
            device.encrypted_activity_handle = ""
            device.activity_started_at = None
        now = int(timezone.now().timestamp())
        if now <= device.activity_timestamp:
            # iOS ignores a push that is not newer than the last one, so the
            # state of this second goes out in the next.
            return DeliveryResult("deferred", "activity_ordering", retry_after=1)
        covered = await sync_to_async(self.repo.due_activity)(job)
        payloads = [job.payload, *(payload for _, payload in covered)]
        active, finished = await sync_to_async(messages.current_rows)(
            self.activity, device
        )
        snapshot = messages.activity_snapshot(device, active, finished)
        push = _activity_push(device, snapshot)
        if push is None:
            return DeliveryResult("failed", "activity_not_shown")
        await sync_to_async(self.repo.stamp_activity)(device.id, now)
        ending = push.type == "activity_end"
        result = await self.proxy.send(
            ProxyMessage(
                handle=decrypt_value(push.encrypted_handle),
                type=push.type,
                payload=self._seal(device, snapshot, ACTIVITY_PADDED_SIZE),
                ttl=ttl,
                timestamp=now,
                dismissal_date=now if ending else None,
                urgent=push.type == "activity_update"
                and any(payload.get("urgent") for payload in payloads),
            )
        )
        await self._settle_activity(device, push, result)
        if result.status == "sent":
            await sync_to_async(self.repo.supersede)([key for key, _ in covered])
            # When the next checked-off run leaves, including those not shown.
            expiry = min(
                (
                    activity_expiry(row.finished_at)
                    for row in finished
                    if row.finished_at
                ),
                default=None,
            )
            await sync_to_async(self.repo.schedule_expiry)(
                device, expiry, activity_refresh(device)
            )
        return result

    async def _settle_activity(
        self, device: MobileDevice, push: _ActivityPush, result: DeliveryResult
    ) -> None:
        """Record what a Live Activity push did to the device's activity."""
        handle = push.encrypted_handle
        if push.type == "activity_start":
            if result.status == "invalid":
                await sync_to_async(self.repo.clear_activity_start)(device.id, handle)
            elif result.status == "sent":
                await sync_to_async(self.repo.mark_activity_started)(
                    device.id, timezone.now()
                )
        elif result.status == "invalid" or (
            push.type == "activity_end" and result.status == "sent"
        ):
            await sync_to_async(self.repo.clear_activity)(device.id, handle)

    @staticmethod
    def _seal(device: MobileDevice, plaintext: JsonObject, padded_size: int) -> str:
        """Encrypt for this installation only; the proxy relays ciphertext."""
        return encrypt(
            messages.encode(plaintext),
            receiver_key=device.encryption_key,
            auth_secret=decrypt_value(device.encrypted_auth_secret),
            padded_size=padded_size,
        )
