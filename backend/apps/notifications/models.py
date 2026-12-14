"""Push proxy destinations and a durable, bounded delivery outbox."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.db import models
from django.utils import timezone
from pydantic import JsonValue

from apps.organizations.models import owning_organization, owning_user
from common.models import creation_timestamp, uuid_primary_key

if TYPE_CHECKING:
    pass


class MobileDevice(models.Model):
    """One installation, scoped to the signed-in user and organization.

    IDs are random installation capabilities, not hardware identifiers. The
    backend never sees native APNs/FCM tokens: it stores the push proxy's opaque
    handles and the device's public encryption key. Handles and the auth secret
    are encrypted at rest and never returned through the public API. A
    registration is valid only while its user's password is unchanged
    (``auth_hash``).
    """

    id = uuid_primary_key()
    user = owning_user()
    user_id: int
    organization = owning_organization()
    organization_id: uuid.UUID
    platform: models.CharField[str, str] = models.CharField(
        max_length=7, choices=[("ios", "iOS"), ("android", "Android")]
    )
    encrypted_push_handle: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    push_handle_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )
    # RFC 8291 receiver key (public) and auth secret of this installation.
    encryption_key: models.CharField[str, str] = models.CharField(
        max_length=100, blank=True, default=""
    )
    encrypted_auth_secret: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    notifications_enabled: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    notifications_enabled_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    live_activities_enabled: models.BooleanField[bool, bool] = models.BooleanField(
        default=False
    )
    encrypted_activity_handle: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    #: The push-to-start token's handle (iOS 17.2 and later): the server starts
    #: the Live Activity while none is shown. The hash finds the same token
    #: registered for another account or organization.
    encrypted_activity_start_handle: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    activity_start_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )
    #: When the shown Live Activity started, or its push-to-start was sent
    #: while no activity handle is registered yet.
    activity_started_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: Hash of the key the app's native code reports the shown Live Activity
    #: with; it runs in the background, without the user's session.
    activity_key_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    #: Unix second of the last Live Activity push. iOS ignores a push whose
    #: timestamp is not newer than the last one it applied.
    activity_timestamp: models.PositiveBigIntegerField[int, int] = (
        models.PositiveBigIntegerField(default=0)
    )
    auth_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    last_seen_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    created_at = creation_timestamp()

    def __str__(self) -> str:
        return f"{self.platform} installation {self.id}"


class PushDelivery(models.Model):
    """Idempotent work that survives process restarts and proxy outages."""

    id = uuid_primary_key()
    device: models.ForeignKey[MobileDevice] = models.ForeignKey(
        MobileDevice, on_delete=models.CASCADE
    )
    device_id: uuid.UUID
    event_key: models.CharField[str, str] = models.CharField(max_length=255)
    kind: models.CharField[str, str] = models.CharField(
        max_length=8, choices=[("alert", "Alert"), ("activity", "Activity")]
    )
    payload: models.JSONField[dict[str, JsonValue], dict[str, JsonValue]] = (
        models.JSONField(default=dict)
    )
    #: pending, sent, failed, expired, or superseded (an activity refresh that
    #: another push of the same device's current state covered).
    status: models.CharField[str, str] = models.CharField(
        max_length=10, default="pending", db_index=True
    )
    attempts: models.PositiveIntegerField[int, int] = models.PositiveIntegerField(
        default=0
    )
    #: The next attempt, not before this time.
    available_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now, db_index=True
    )
    #: When the delivery first became due (later than ``created_at`` for
    #: scheduled refreshes); its lifetime counts from here.
    due_at: models.DateTimeField[datetime, datetime] = models.DateTimeField(
        default=timezone.now
    )
    locked_until: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    claim_token: models.UUIDField[uuid.UUID | None, uuid.UUID | None] = (
        models.UUIDField(null=True, blank=True)
    )
    # Only bounded proxy error codes; never response bodies or destinations.
    error_code: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    created_at = creation_timestamp()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["device", "event_key", "kind"],
                name="mobile_delivery_event_uniq",
            )
        ]
        indexes = [
            models.Index(
                fields=["status", "available_at"], name="mobile_delivery_due_idx"
            )
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.event_key} ({self.status})"
