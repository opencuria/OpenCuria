"""ORM operations for push proxy destinations and outbox claims."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F, Q, Value
from django.db.models.functions import Greatest
from django.utils import timezone
from pydantic import JsonValue

from common.exceptions import NotFoundError

from .models import MobileDevice, PushDelivery

#: An outbox payload (JSON object).
Payload = dict[str, JsonValue]
#: The fields of a device that shows no Live Activity.
_NO_ACTIVITY: dict[str, str | datetime | None] = {
    "encrypted_activity_handle": "",
    "activity_handle_hash": "",
    "activity_started_at": None,
    "activity_state_digest": "",
    "activity_phases_digest": "",
}


@dataclass(frozen=True)
class DeviceRegistration:
    """One installation's registration; handles and secret already encrypted."""

    device_id: uuid.UUID
    user_id: int
    org_id: uuid.UUID
    platform: str
    notifications_enabled: bool
    live_activities_enabled: bool
    encrypted_push_handle: str
    push_handle_hash: str
    encryption_key: str
    encrypted_auth_secret: str
    auth_hash: str
    encrypted_activity_start_handle: str = ""
    activity_start_hash: str = ""
    activity_key_hash: str = ""
    activity_encryption_key: str = ""
    encrypted_activity_auth_secret: str = ""
    login_session_id: uuid.UUID | None = None


class NotificationRepository:
    """Persist device ownership and support recoverable event delivery."""

    @staticmethod
    def has_devices() -> bool:
        """Keep unused mobile delivery off the harness's database hot path."""
        return MobileDevice.objects.filter(
            Q(notifications_enabled=True) | Q(live_activities_enabled=True)
        ).exists()

    @staticmethod
    def current_device(device_id: uuid.UUID) -> MobileDevice | None:
        """Read preferences and destinations again after claiming queued work."""
        return (
            MobileDevice.objects.select_related("user", "login_session__user")
            .filter(id=device_id)
            .first()
        )

    @staticmethod
    def device_exists(device_id: uuid.UUID) -> bool:
        """Recheck that a loaded registration has not been removed."""
        return MobileDevice.objects.filter(id=device_id).exists()

    @staticmethod
    def device(device_id: uuid.UUID, user_id: int, org_id: uuid.UUID) -> MobileDevice:
        """Hide destinations belonging to other accounts or organizations."""
        device = MobileDevice.objects.filter(
            id=device_id, user_id=user_id, organization_id=org_id
        ).first()
        if device is None:
            raise NotFoundError("Mobile device")
        return device

    @staticmethod
    @transaction.atomic
    def register(registration: DeviceRegistration, *, max_devices: int) -> MobileDevice:
        """Serialize registration and retire a token's previous bindings.

        A new device evicts the member's least recently seen devices beyond
        *max_devices*, with their queued deliveries.
        """
        existing = (
            MobileDevice.objects.select_for_update()
            .filter(id=registration.device_id)
            .first()
        )
        if existing and (
            existing.user_id != registration.user_id
            or existing.organization_id != registration.org_id
        ):
            raise NotFoundError("Mobile device")
        if existing is None:
            _evict_beyond(registration, max_devices)
        if registration.push_handle_hash:
            _retire_previous_bindings(registration)
        if registration.activity_start_hash:
            _retire_previous_starts(registration)
        defaults: dict[str, object] = {
            "user_id": registration.user_id,
            "organization_id": registration.org_id,
            "platform": registration.platform,
            "notifications_enabled": registration.notifications_enabled,
            "live_activities_enabled": registration.live_activities_enabled,
            "encrypted_push_handle": registration.encrypted_push_handle,
            "push_handle_hash": registration.push_handle_hash,
            "encryption_key": registration.encryption_key,
            "encrypted_auth_secret": registration.encrypted_auth_secret,
            "auth_hash": registration.auth_hash,
            "login_session_id": registration.login_session_id,
            "encrypted_activity_start_handle": (
                registration.encrypted_activity_start_handle
            ),
            "activity_start_hash": registration.activity_start_hash,
            "activity_key_hash": registration.activity_key_hash,
            "activity_encryption_key": registration.activity_encryption_key,
            "encrypted_activity_auth_secret": (
                registration.encrypted_activity_auth_secret
            ),
            "notifications_enabled_at": _enabled_at(existing, registration),
            "last_seen_at": timezone.now(),
        }
        if existing and not registration.live_activities_enabled:
            defaults |= _NO_ACTIVITY | {"activity_due_at": None}
        device, _ = MobileDevice.objects.update_or_create(
            id=registration.device_id, defaults=defaults
        )
        if not device.notifications_enabled:
            PushDelivery.objects.filter(device=device, status="pending").delete()
        return device

    @staticmethod
    @transaction.atomic
    def show_activity(
        device: MobileDevice,
        *,
        encrypted_handle: str,
        handle_hash: str,
        started_at: datetime,
        timestamp: int = 0,
    ) -> None:
        """Bind the activity on the phone's screen to this registration alone.

        The phone shows one Live Activity; the same one reported for another
        account or organization before is theirs no more. Its pushes must be
        newer than *timestamp*.
        """
        MobileDevice.objects.filter(activity_handle_hash=handle_hash).exclude(
            id=device.id
        ).update(**_NO_ACTIVITY)
        MobileDevice.objects.filter(id=device.id).update(
            **_NO_ACTIVITY
            | {
                "encrypted_activity_handle": encrypted_handle,
                "activity_handle_hash": handle_hash,
                "activity_started_at": started_at,
                "activity_dismissed_at": None,
                "last_seen_at": timezone.now(),
            },
            activity_timestamp=Greatest("activity_timestamp", Value(timestamp)),
        )

    @staticmethod
    def hide_activity(device: MobileDevice, *, is_dismissed: bool) -> None:
        """Forget the shown activity, which the user swiped away or the app ended."""
        now = timezone.now()
        changes: dict[str, datetime] = {"activity_hidden_at": now, "last_seen_at": now}
        if is_dismissed:
            changes["activity_dismissed_at"] = now
        MobileDevice.objects.filter(id=device.id).update(**_NO_ACTIVITY | changes)

    @staticmethod
    def mark_activity_started(device: MobileDevice, started_at: datetime) -> bool:
        """Record a push-to-start; False if the app reported anything since."""
        return bool(
            MobileDevice.objects.filter(
                id=device.id,
                encrypted_activity_handle="",
                encrypted_activity_start_handle=device.encrypted_activity_start_handle,
                activity_started_at=device.activity_started_at,
                last_seen_at=device.last_seen_at,
            ).update(activity_started_at=started_at)
        )

    @staticmethod
    def unmark_activity_started(device: MobileDevice, started_at: datetime) -> None:
        """Undo :meth:`mark_activity_started`: the start was refused."""
        MobileDevice.objects.filter(
            id=device.id, encrypted_activity_handle="", activity_started_at=started_at
        ).update(activity_started_at=device.activity_started_at)

    @staticmethod
    def clear_activity_start(device_id: uuid.UUID, encrypted_handle: str) -> None:
        """Forget a push-to-start handle the proxy rejected, unless rotated since."""
        MobileDevice.objects.filter(
            id=device_id, encrypted_activity_start_handle=encrypted_handle
        ).update(encrypted_activity_start_handle="", activity_start_hash="")

    @staticmethod
    def remove(device: MobileDevice) -> None:
        """Delete encrypted destinations and all queued deliveries on sign-out."""
        device.delete()

    @staticmethod
    def remove_revoked(device: MobileDevice) -> None:
        """Delete a registration its session ended, unless the app renewed it."""
        MobileDevice.objects.filter(
            id=device.id,
            auth_hash=device.auth_hash,
            login_session_id=device.login_session_id,
        ).delete()

    @staticmethod
    def clear_activity(device: MobileDevice, **changes: datetime | None) -> None:
        """Forget the activity a push ended, unless the app reported another since."""
        MobileDevice.objects.filter(
            id=device.id, encrypted_activity_handle=device.encrypted_activity_handle
        ).update(**_NO_ACTIVITY | changes)

    @staticmethod
    def clear_push_handle(device_id: uuid.UUID, encrypted_handle: str) -> None:
        """Invalidate only the destination the proxy rejected."""
        MobileDevice.objects.filter(
            id=device_id, encrypted_push_handle=encrypted_handle
        ).update(
            encrypted_push_handle="", push_handle_hash="", notifications_enabled=False
        )

    @staticmethod
    def devices_for_owner(
        org_id: uuid.UUID, user_id: int, *, seen_since: datetime
    ) -> list[MobileDevice]:
        """Read the owner's registrations within the supplied freshness window."""
        return list(
            MobileDevice.objects.filter(
                organization_id=org_id,
                user_id=user_id,
                last_seen_at__gte=seen_since,
            )
        )

    @staticmethod
    def devices_of_sessions(session_ids: list[uuid.UUID]) -> list[uuid.UUID]:
        """Return the IDs of the devices registered by a user's ended sessions.

        LEGACY(device-without-session): a registration of an earlier release
        names no session. It may belong to any of its user's, so it ends with
        the first one that does.
        """
        MobileDevice.objects.filter(
            login_session=None, user__login_sessions__in=session_ids
        ).update(login_session_id=session_ids[0])
        return list(
            MobileDevice.objects.filter(login_session_id__in=session_ids).values_list(
                "id", flat=True
            )
        )

    @staticmethod
    def enqueue(
        device: MobileDevice, event_key: str, payload: Payload, due_at: datetime
    ) -> None:
        """Queue an alert for *due_at*, once per event."""
        PushDelivery.objects.get_or_create(
            device=device,
            event_key=event_key,
            defaults={"payload": payload, "available_at": due_at, "due_at": due_at},
        )

    @staticmethod
    @transaction.atomic
    def claim(lease: timedelta) -> PushDelivery | None:
        """Claim one due job with a recoverable lease and per-device ordering."""
        now = timezone.now()
        leased_devices = PushDelivery.objects.filter(
            locked_until__gt=now, status="pending"
        ).values("device_id")
        job = (
            PushDelivery.objects.filter(status="pending", available_at__lte=now)
            .filter(Q(locked_until__isnull=True) | Q(locked_until__lte=now))
            .exclude(device_id__in=leased_devices)
            .order_by("due_at", "id")
            .first()
        )
        if job is None:
            return None
        token = uuid.uuid4()
        claimed = (
            PushDelivery.objects.filter(
                id=job.id, status="pending", available_at__lte=now
            )
            .filter(Q(locked_until__isnull=True) | Q(locked_until__lte=now))
            .update(
                locked_until=now + lease,
                claim_token=token,
                attempts=F("attempts") + 1,
            )
        )
        if not claimed:
            return None
        return PushDelivery.objects.select_related("device__user").get(id=job.id)

    @staticmethod
    def settle(job: PushDelivery, status: str, code: str = "", delay: int = 0) -> None:
        """Fence acknowledgements from expired workers after a restart."""
        PushDelivery.objects.filter(id=job.id, claim_token=job.claim_token).update(
            status=status,
            error_code=code[:64],
            locked_until=None,
            claim_token=None,
            available_at=timezone.now() + timedelta(seconds=delay),
        )

    @staticmethod
    def request_activity(device_ids: list[uuid.UUID], due_at: datetime) -> None:
        """Have the worker look at the devices' Live Activities by *due_at*."""
        MobileDevice.objects.filter(
            Q(activity_due_at__isnull=True) | Q(activity_due_at__gt=due_at),
            id__in=device_ids,
            live_activities_enabled=True,
        ).update(activity_due_at=due_at)

    @classmethod
    def claim_activity(cls, lease: timedelta) -> MobileDevice | None:
        """Claim the device whose Live Activity is due, for one worker at a time.

        The device comes due again when the lease ends without
        :meth:`settle_activity`.
        """
        now = timezone.now()
        due = MobileDevice.objects.filter(
            Q(activity_locked_until__isnull=True) | Q(activity_locked_until__lte=now),
            live_activities_enabled=True,
            activity_due_at__lte=now,
        )
        device_id = (
            due.order_by("activity_due_at", "id").values_list("id", flat=True).first()
        )
        if device_id is None:
            return None
        until = now + lease
        claimed = due.filter(id=device_id).update(
            activity_locked_until=until, activity_due_at=until
        )
        return cls.current_device(device_id) if claimed else None

    @staticmethod
    @transaction.atomic
    def settle_activity(
        device: MobileDevice, due_at: datetime | None, *, failed: bool = False
    ) -> None:
        """Release a claimed device until *due_at*.

        A look requested since the claim comes first, except after a failure:
        the next attempt reads the newest state anyway.
        """
        claimed = MobileDevice.objects.filter(
            id=device.id, activity_locked_until=device.activity_locked_until
        )
        attempts = device.activity_attempts + 1 if failed else 0
        released = {"activity_locked_until": None, "activity_attempts": attempts}
        # The claim made it due at the end of its lease.
        unasked = (
            claimed
            if failed
            else claimed.filter(activity_due_at=F("activity_locked_until"))
        )
        if not unasked.update(**released, activity_due_at=due_at):
            claimed.update(**released)

    @staticmethod
    def stamp_activity(device_id: uuid.UUID, timestamp: int) -> None:
        """Record a Live Activity push's timestamp before sending it.

        What the phone shows is unknown until :meth:`record_activity_push`, so
        the next look sends the state again if this push fails.
        """
        MobileDevice.objects.filter(
            id=device_id, activity_timestamp__lt=timestamp
        ).update(
            activity_timestamp=timestamp,
            activity_state_digest="",
            activity_phases_digest="",
        )

    @staticmethod
    def record_activity_push(
        device: MobileDevice, *, state_digest: str, phases_digest: str
    ) -> None:
        """Remember what was pushed, unless the app reported another activity."""
        MobileDevice.objects.filter(
            id=device.id, encrypted_activity_handle=device.encrypted_activity_handle
        ).update(
            activity_state_digest=state_digest, activity_phases_digest=phases_digest
        )

    @staticmethod
    def prune(*, deliveries_before: datetime, devices_before: datetime) -> None:
        """Remove outbox rows and registrations older than the supplied cutoffs."""
        PushDelivery.objects.filter(created_at__lt=deliveries_before).delete()
        MobileDevice.objects.filter(last_seen_at__lt=devices_before).delete()


def _evict_beyond(registration: DeviceRegistration, max_devices: int) -> None:
    """Make room for a new device: drop the member's least recently seen ones."""
    devices = list(
        MobileDevice.objects.select_for_update()
        .filter(user_id=registration.user_id, organization_id=registration.org_id)
        .order_by("-last_seen_at", "-id")
        .values_list("id", flat=True)
    )
    MobileDevice.objects.filter(id__in=devices[max_devices - 1 :]).delete()


def _retire_previous_bindings(registration: DeviceRegistration) -> None:
    """Remove other registrations of the same native token.

    The proxy issues the same handle for the same native token, so an equal
    hash is this phone registered again or by another account. The same
    member's registrations in other organizations stay: one phone receives
    the pushes of each organization it signed in to.
    """
    previous = (
        MobileDevice.objects.filter(
            push_handle_hash=registration.push_handle_hash,
            platform=registration.platform,
        )
        .exclude(id=registration.device_id)
        .exclude(
            Q(user_id=registration.user_id) & ~Q(organization_id=registration.org_id)
        )
    )
    PushDelivery.objects.filter(device__in=previous).delete()
    previous.delete()


def _retire_previous_starts(registration: DeviceRegistration) -> None:
    """Leave the phone's push-to-start token to this registration alone.

    Runs of other accounts and organizations no longer start an activity; one
    on the screen stays theirs until the app reports otherwise.
    """
    MobileDevice.objects.filter(
        activity_start_hash=registration.activity_start_hash,
        platform=registration.platform,
    ).exclude(id=registration.device_id).update(
        encrypted_activity_start_handle="", activity_start_hash=""
    )


def _enabled_at(
    existing: MobileDevice | None, registration: DeviceRegistration
) -> datetime | None:
    """Return when notifications were turned on; None while they are off."""
    if not registration.notifications_enabled:
        return None
    if existing and existing.notifications_enabled:
        return existing.notifications_enabled_at
    return timezone.now()
