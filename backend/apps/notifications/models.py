"""Push proxy destinations and a durable, bounded delivery outbox."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from django.db import models
from django.utils import timezone
from pydantic import JsonValue

from apps.accounts.models import LoginSession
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
    registration is valid only while the sign-in that made it lasts
    (``login_session``) and its user's password is unchanged (``auth_hash``).
    """

    id = uuid_primary_key()
    user = owning_user()
    user_id: int
    organization = owning_organization()
    organization_id: uuid.UUID
    #: LEGACY(device-without-session): None for a registration of an earlier
    #: release, until the app renews it.
    login_session: models.ForeignKey[LoginSession | None] = models.ForeignKey(
        LoginSession,
        on_delete=models.CASCADE,
        related_name="+",
        null=True,
        blank=True,
    )
    login_session_id: uuid.UUID | None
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
    #: The shown Live Activity's update token (iOS). The hash finds the same
    #: activity reported for another account or organization.
    encrypted_activity_handle: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    activity_handle_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )
    #: The push-to-start token's handle (iOS 17.2 and later), registered only
    #: by members who want runs to start the Live Activity while the app is
    #: closed. The hash finds the same token registered for another account or
    #: organization.
    encrypted_activity_start_handle: models.TextField[str, str] = models.TextField(
        blank=True, default=""
    )
    activity_start_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default="", db_index=True
    )
    #: When the shown Live Activity started, or its push-to-start was sent
    #: while no activity handle is registered yet. On Android, which has no
    #: activity handles: since when the ongoing notification is shown.
    activity_started_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: When the user swiped the Live Activity away; only runs that began later
    #: show it again.
    activity_dismissed_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: When the app last reported that it shows none, for example because
    #: another account's took its place: runs that began before had their
    #: chance and are not started by push.
    activity_hidden_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: Hash of the key the app's native code reports the shown Live Activity
    #: with; it runs in the background, without the user's session.
    activity_key_hash: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    #: The receiver key and auth secret Live Activity pushes are sealed for (iOS):
    #: the process that draws them cannot read the installation's private key.
    #: Empty for earlier apps.
    activity_encryption_key: models.CharField[str, str] = models.CharField(
        max_length=100, blank=True, default="", db_default=""
    )
    encrypted_activity_auth_secret: models.TextField[str, str] = models.TextField(
        blank=True, default="", db_default=""
    )
    #: Unix second of the last Live Activity push, or of the activity's start by
    #: the phone's clock. iOS ignores a push whose timestamp is not newer.
    activity_timestamp: models.PositiveBigIntegerField[int, int] = (
        models.PositiveBigIntegerField(default=0)
    )
    #: Digests of the last pushed state and of its phases alone: the same state
    #: is not pushed twice, and new phases are pushed at once.
    activity_state_digest: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    activity_phases_digest: models.CharField[str, str] = models.CharField(
        max_length=64, blank=True, default=""
    )
    #: When the worker next compares the Live Activity with the running
    #: agents; None while there is nothing to wait for.
    activity_due_at: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True, db_index=True)
    )
    activity_locked_until: models.DateTimeField[datetime | None, datetime | None] = (
        models.DateTimeField(null=True, blank=True)
    )
    #: Failed attempts since the last push that worked.
    activity_attempts: models.PositiveIntegerField[int, int] = (
        models.PositiveIntegerField(default=0)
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
    """An alert to deliver once, across process restarts and proxy outages."""

    id = uuid_primary_key()
    device: models.ForeignKey[MobileDevice] = models.ForeignKey(
        MobileDevice, on_delete=models.CASCADE
    )
    device_id: uuid.UUID
    event_key: models.CharField[str, str] = models.CharField(max_length=255)
    payload: models.JSONField[dict[str, JsonValue], dict[str, JsonValue]] = (
        models.JSONField(default=dict)
    )
    #: pending, sent, failed or expired.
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
    #: When the delivery first became due; its lifetime counts from here.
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
                fields=["device", "event_key"], name="mobile_delivery_event_uniq"
            )
        ]
        indexes = [
            models.Index(
                fields=["status", "available_at"], name="mobile_delivery_due_idx"
            )
        ]

    def __str__(self) -> str:
        return f"{self.event_key} ({self.status})"
