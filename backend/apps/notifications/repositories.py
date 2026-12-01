"""ORM operations for push proxy destinations and outbox claims."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from common.exceptions import NotFoundError

from .models import MobileDevice, PushDelivery

RECONCILE_PREFIX = "reconcile:"
EXPIRY_PREFIX = "expire:"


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
        return MobileDevice.objects.select_related("user").filter(id=device_id).first()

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
    def register(
        device_id: uuid.UUID,
        user_id: int,
        org_id: uuid.UUID,
        *,
        max_devices: int,
        **fields: Any,
    ) -> MobileDevice:
        """Serialize registration and retire a token's previous bindings.

        A new device evicts the member's least recently seen devices beyond
        *max_devices*, with their queued deliveries.
        """
        existing = MobileDevice.objects.select_for_update().filter(id=device_id).first()
        if existing and (
            existing.user_id != user_id or existing.organization_id != org_id
        ):
            raise NotFoundError("Mobile device")
        if existing is None:
            devices = list(
                MobileDevice.objects.select_for_update()
                .filter(user_id=user_id, organization_id=org_id)
                .order_by("-last_seen_at", "-id")
                .values_list("id", flat=True)
            )
            MobileDevice.objects.filter(id__in=devices[max_devices - 1 :]).delete()
        # The proxy issues the same handle for the same native token, so an
        # equal hash is this phone registered again or by another account. The
        # same member's registrations in other organizations stay: one phone
        # receives the pushes of each organization it signed in to.
        handle_hash = fields.get("push_handle_hash")
        if handle_hash:
            previous = (
                MobileDevice.objects.filter(
                    push_handle_hash=handle_hash, platform=fields["platform"]
                )
                .exclude(id=device_id)
                .exclude(Q(user_id=user_id) & ~Q(organization_id=org_id))
            )
            PushDelivery.objects.filter(device__in=previous).delete()
            previous.delete()
        if existing and not fields.get("live_activities_enabled"):
            fields.update(encrypted_activity_handle="")
        fields["notifications_enabled_at"] = (
            (
                existing.notifications_enabled_at
                if existing and existing.notifications_enabled
                else timezone.now()
            )
            if fields.get("notifications_enabled")
            else None
        )
        device, _ = MobileDevice.objects.update_or_create(
            id=device_id,
            defaults={
                "user_id": user_id,
                "organization_id": org_id,
                **fields,
                "last_seen_at": timezone.now(),
            },
        )
        if not device.notifications_enabled:
            PushDelivery.objects.filter(
                device=device, kind="alert", status="pending"
            ).delete()
        return device

    @staticmethod
    def update_activity(device: MobileDevice, encrypted_handle: str) -> None:
        """Replace an activity handle atomically; never keep old destinations."""
        MobileDevice.objects.filter(id=device.id).update(
            encrypted_activity_handle=encrypted_handle,
            last_seen_at=timezone.now(),
        )

    @staticmethod
    def remove(device: MobileDevice) -> None:
        """Delete encrypted destinations and all queued deliveries on sign-out."""
        device.delete()

    @staticmethod
    def clear_activity(device_id: uuid.UUID, encrypted_handle: str) -> None:
        """A stale proxy response cannot remove a newly rotated handle."""
        MobileDevice.objects.filter(
            id=device_id, encrypted_activity_handle=encrypted_handle
        ).update(encrypted_activity_handle="")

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
    def enqueue(
        device: MobileDevice,
        event_key: str,
        kind: str,
        payload: dict,
        *,
        due_at: datetime | None = None,
    ) -> None:
        """Use a database uniqueness constraint for repeat-safe event receivers.

        A delivery with *due_at* is held back until then.
        """
        due = due_at or timezone.now()
        PushDelivery.objects.get_or_create(
            device=device,
            event_key=event_key,
            kind=kind,
            defaults={"payload": payload, "available_at": due, "due_at": due},
        )

    @staticmethod
    @transaction.atomic
    def enqueue_reconcile(device: MobileDevice, payload: dict) -> None:
        """Queue one Live Activity reconcile, replacing the device's earlier ones.

        Keeps repeated activity registrations from growing the shared outbox.
        """
        PushDelivery.objects.filter(
            device=device, event_key__startswith=RECONCILE_PREFIX
        ).delete()
        PushDelivery.objects.create(
            device=device,
            event_key=f"{RECONCILE_PREFIX}{uuid.uuid4()}",
            kind="activity",
            payload=payload,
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
    def defer(job: PushDelivery, delay: int, code: str = "") -> None:
        """Release a claimed job unattempted; it is due again in *delay* seconds."""
        PushDelivery.objects.filter(id=job.id, claim_token=job.claim_token).update(
            attempts=F("attempts") - 1,
            error_code=code[:64],
            locked_until=None,
            claim_token=None,
            available_at=timezone.now() + timedelta(seconds=delay),
        )

    @staticmethod
    def due_activity(job: PushDelivery) -> list[tuple[uuid.UUID, dict]]:
        """The device's other due activity jobs, with their payloads.

        The claim's per-device lease keeps other workers off them.
        """
        return list(
            PushDelivery.objects.filter(
                device_id=job.device_id,
                kind="activity",
                status="pending",
                available_at__lte=timezone.now(),
            )
            .exclude(id=job.id)
            .values_list("id", "payload")
        )

    @staticmethod
    def supersede(job_ids: list[uuid.UUID]) -> None:
        """Settle activity jobs that a push of the current state covered."""
        PushDelivery.objects.filter(id__in=job_ids, status="pending").update(
            status="superseded", locked_until=None, claim_token=None
        )

    @staticmethod
    def stamp_activity(device_id: uuid.UUID, timestamp: int) -> None:
        """Record a Live Activity push's timestamp before sending it."""
        MobileDevice.objects.filter(
            id=device_id, activity_timestamp__lt=timestamp
        ).update(activity_timestamp=timestamp)

    @staticmethod
    @transaction.atomic
    def schedule_expiry(
        device: MobileDevice, due_at: datetime | None, payload: dict
    ) -> None:
        """Keep one future activity refresh, at *due_at*; none when it is None.

        Replaces the device's other future expiry refreshes.
        """
        key = f"{EXPIRY_PREFIX}{int(due_at.timestamp())}" if due_at else ""
        PushDelivery.objects.filter(
            device=device,
            event_key__startswith=EXPIRY_PREFIX,
            status="pending",
            available_at__gt=timezone.now(),
        ).exclude(event_key=key).delete()
        if due_at:
            PushDelivery.objects.get_or_create(
                device=device,
                event_key=key,
                kind="activity",
                defaults={"payload": payload, "available_at": due_at, "due_at": due_at},
            )

    @staticmethod
    def activity_devices(*, seen_since: datetime) -> list[MobileDevice]:
        """Read iOS activity destinations within the supplied freshness window."""
        return list(
            MobileDevice.objects.filter(
                live_activities_enabled=True,
                platform="ios",
                last_seen_at__gte=seen_since,
            ).exclude(encrypted_activity_handle="")
        )

    @staticmethod
    def prune(*, deliveries_before: datetime, devices_before: datetime) -> None:
        """Remove outbox rows and registrations older than the supplied cutoffs."""
        PushDelivery.objects.filter(created_at__lt=deliveries_before).delete()
        MobileDevice.objects.filter(last_seen_at__lt=devices_before).delete()
