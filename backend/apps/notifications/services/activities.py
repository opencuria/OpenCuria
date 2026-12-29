"""Keep each device's Live Activity in step with the user's running agents.

The state is read right before each push and sealed for the one device. iOS
shows it as a Live Activity with its own push tokens; Android gets the same
state as an encrypted message, which the app turns into an ongoing
notification.
"""

from __future__ import annotations

from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta

import structlog
from asgiref.sync import sync_to_async
from cryptography.fernet import InvalidToken
from django.utils import timezone

from apps.notifications.encryption import ACTIVITY_PADDED_SIZE, encrypt
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    ACTIVITY_LIFETIME,
    ACTIVITY_STALE,
    ACTIVITY_START_LIFETIME,
    CLAIM_LEASE,
    retry_delay,
)
from apps.notifications.proxy import DeliveryResult, MessageType, ProxyMessage
from apps.notifications.services import messages
from apps.notifications.services.activity_plan import (
    ActivityPlan,
    is_shown,
    plan_activity,
)
from apps.notifications.services.messages import ActivityState, JsonObject
from apps.notifications.services.sender import REVOKED, DeviceSender
from common.utils import decrypt_value

log = structlog.get_logger(__name__)
#: Marks an Android message as activity state; alerts have no such type.
ANDROID_ACTIVITY_TYPE = "opencuria.live-activity"
_PUSH_TYPES: dict[str, MessageType] = {
    "start": "activity_start",
    "update": "activity_update",
    "end": "activity_end",
}
_DONE = DeliveryResult("sent")


class ActivityDelivery(DeviceSender):
    """Bring one due device up to date at a time."""

    async def next_attempt(self) -> Coroutine[None, None, None] | None:
        """Claim the next due device and return its update; None when none is due."""
        device = await sync_to_async(self.repo.claim_activity)(CLAIM_LEASE)
        return None if device is None else self._attempt(device)

    async def _attempt(self, device: MobileDevice) -> None:
        due_at: datetime | None = None
        try:
            result, due_at = await self.refresh(device)
        except (ValueError, InvalidToken):
            # Malformed stored keys; the app registers new ones.
            result = DeliveryResult("failed", "invalid_destination")
        except Exception:
            # Job boundary, like an alert's: retried, and never logged with
            # handles, keys or plaintext.
            log.exception(
                "live_activity_refresh_failed",
                device_id=str(device.id),
                secret_safe=True,
            )
            result = DeliveryResult("retry", "refresh_failed")
        failed = result.status == "retry"
        if failed:
            delay = retry_delay(device.activity_attempts + 1, result.retry_after)
            due_at = timezone.now() + timedelta(seconds=delay)
        if result.status != "sent":
            log.info(
                "live_activity_push_not_sent",
                device_id=str(device.id),
                status=result.status,
                code=result.code,
            )
        await sync_to_async(self.repo.settle_activity)(device, due_at, failed=failed)

    async def refresh(
        self, device: MobileDevice
    ) -> tuple[DeliveryResult, datetime | None]:
        """Send what the device's activity needs; return when to look again."""
        if unreachable := self.unreachable(device):
            return DeliveryResult("failed", unreachable), None
        if until := self.renewable_until(device):
            return _DONE, until
        refusal = await self.refusal(device)
        state, plan = await self._compare(device, is_refused=bool(refusal))
        if plan.push and int(state.read_at.timestamp()) <= device.activity_timestamp:
            # iOS ignores a push that is not newer than the last one.
            return _DONE, datetime.fromtimestamp(device.activity_timestamp + 1, UTC)
        result, due_at = _DONE, plan.due_at
        if plan.push == "start":
            result, due_at = await self._start(device, state, plan)
        elif plan.push == "update":
            result, due_at = await self._update(device, state, plan)
        elif plan.push == "end":
            result = await self._send(device, state, plan)
            if result.status == "invalid" and device.platform == "android":
                await self._forget_destination(device)
            elif result.status != "retry":
                await sync_to_async(self.repo.clear_activity)(device)
        if refusal == REVOKED and result.status != "retry":
            await sync_to_async(self.repo.remove_revoked)(device)
        return result, due_at

    async def _compare(
        self, device: MobileDevice, *, is_refused: bool
    ) -> tuple[ActivityState, ActivityPlan]:
        """Read the runs the device may show and plan its next push."""
        now, shown = timezone.now(), is_shown(device)
        if is_refused:
            # The user's runs are none of this phone's business any more.
            plan = ActivityPlan("end") if shown else ActivityPlan()
            return ActivityState(now, [], []), plan
        state = await sync_to_async(messages.read_state)(
            self.activity, device, now, linger=shown
        )
        return state, plan_activity(device, state)

    async def _start(
        self, device: MobileDevice, state: ActivityState, plan: ActivityPlan
    ) -> tuple[DeliveryResult, datetime | None]:
        """Start an activity, recorded first: at most one, whatever happens next."""
        if not await sync_to_async(self.repo.mark_activity_started)(
            device, state.read_at
        ):
            # The app reported something while the runs were read.
            return _DONE, state.read_at
        result = await self._send(device, state, plan)
        if result.status == "sent":
            await self._record(device, plan)
            return result, plan.due_at
        if device.platform == "android":
            if result.status == "invalid":
                await self._forget_destination(device)
            # Another attempt replaces the notification if this one arrived.
            return result, None
        if result.in_doubt:
            return _DONE, plan.due_at
        await sync_to_async(self.repo.unmark_activity_started)(device, state.read_at)
        if result.status == "invalid":
            await sync_to_async(self.repo.clear_activity_start)(
                device.id, device.encrypted_activity_start_handle
            )
        return result, None

    async def _update(
        self, device: MobileDevice, state: ActivityState, plan: ActivityPlan
    ) -> tuple[DeliveryResult, datetime | None]:
        result = await self._send(device, state, plan)
        if result.status == "sent":
            await self._record(device, plan)
        elif result.status == "invalid" and device.platform == "android":
            await self._forget_destination(device)
            return result, None
        elif result.status == "invalid":
            # Gone from the phone at some time after the last push that
            # worked: runs that began since then may show it again.
            await sync_to_async(self.repo.clear_activity)(
                device,
                activity_dismissed_at=datetime.fromtimestamp(
                    device.activity_timestamp, UTC
                ),
            )
            return result, state.read_at
        return result, plan.due_at

    async def _record(self, device: MobileDevice, plan: ActivityPlan) -> None:
        await sync_to_async(self.repo.record_activity_push)(
            device, state_digest=plan.state_digest, phases_digest=plan.phases_digest
        )

    async def _forget_destination(self, device: MobileDevice) -> None:
        await sync_to_async(self.repo.clear_activity)(device)
        await sync_to_async(self.repo.clear_push_handle)(
            device.id, device.encrypted_push_handle
        )

    async def _send(
        self, device: MobileDevice, state: ActivityState, plan: ActivityPlan
    ) -> DeliveryResult:
        timestamp = int(state.read_at.timestamp())
        await sync_to_async(self.repo.stamp_activity)(device.id, timestamp)
        if device.platform == "android":
            return await self.proxy.send(self._android_message(device, state))
        return await self.proxy.send(self._ios_message(device, state, plan, timestamp))

    def _android_message(
        self, device: MobileDevice, state: ActivityState
    ) -> ProxyMessage:
        snapshot = messages.activity_snapshot(device, state)
        content: JsonObject = {
            "type": ANDROID_ACTIVITY_TYPE,
            "state": snapshot,
        }
        return ProxyMessage(
            handle=decrypt_value(device.encrypted_push_handle),
            type="alert",
            payload=self.seal(device, content, ACTIVITY_PADDED_SIZE),
            # An older state is not shown. Google stores 100 messages for a phone
            # that is offline and drops all of them, alerts too, beyond that.
            ttl=int(ACTIVITY_STALE.total_seconds()),
        )

    @classmethod
    def _seal_live_activity(cls, device: MobileDevice, snapshot: JsonObject) -> str:
        """Encrypt for the process that draws Live Activities on an iPhone.

        iOS keeps the installation's private key from it, so the app registers
        a key of the activity's own. Earlier apps have none.
        """
        if not device.activity_encryption_key:
            return cls.seal(device, snapshot, ACTIVITY_PADDED_SIZE)
        return encrypt(
            messages.encode(snapshot),
            receiver_key=device.activity_encryption_key,
            auth_secret=decrypt_value(device.encrypted_activity_auth_secret),
            padded_size=ACTIVITY_PADDED_SIZE,
        )

    def _ios_message(
        self,
        device: MobileDevice,
        state: ActivityState,
        plan: ActivityPlan,
        timestamp: int,
    ) -> ProxyMessage:
        handle, lifetime = device.encrypted_activity_handle, ACTIVITY_LIFETIME
        if plan.push == "start":
            handle = device.encrypted_activity_start_handle
            lifetime = ACTIVITY_START_LIFETIME
        return ProxyMessage(
            handle=decrypt_value(handle),
            type=_PUSH_TYPES[plan.push or "update"],
            payload=self._seal_live_activity(
                device, messages.activity_snapshot(device, state)
            ),
            ttl=int(lifetime.total_seconds()),
            timestamp=timestamp,
            dismissal_date=timestamp if plan.push == "end" else None,
            urgent=plan.push == "update" and plan.urgent,
        )
