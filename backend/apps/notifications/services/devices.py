"""Mobile device registration: opt-ins, proxy handles and device keys."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from django.utils import timezone

from apps.accounts.models import User
from apps.notifications.configuration import PushSettings, get_push_settings
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    ACTIVITY_CLOCK_SKEW,
    MAX_DEVICES_PER_MEMBER,
    registration_auth_hash,
)
from apps.notifications.repositories import DeviceRegistration
from apps.notifications.schemas import ActivityRegistrationIn, DeviceRegistrationIn
from apps.notifications.services.activity_plan import (
    is_known,
    is_shown,
    start_may_arrive,
)
from apps.notifications.services.messages import activity_snapshot, read_state
from apps.notifications.services.stores import NotificationStores
from common.exceptions import AuthenticationError, NotFoundError
from common.utils import encrypt_value, hash_token, verify_token


class NotificationService(NotificationStores):
    """Members register their own installations; nothing here sends."""

    @property
    def push_settings(self) -> PushSettings:
        """The current proxy settings (cached per process and secret key)."""
        return get_push_settings()

    def capabilities(self, user: User, org_id: uuid.UUID) -> dict[str, str | None]:
        """Tell members which push proxy and server key devices register with."""
        self.organizations.require_membership(user, org_id)
        return self.push_settings.capabilities()

    def register(
        self,
        user: User,
        org_id: uuid.UUID,
        device_id: uuid.UUID,
        data: DeviceRegistrationIn,
        *,
        login_session_id: uuid.UUID | None = None,
    ) -> MobileDevice:
        """Save opt-ins without granting access to another user's runs.

        The registration ends with *login_session_id*, the sign-in it is made
        with.

        Live Activities stay off on iOS without the activity key the app
        reports them with (apps before it keep their notifications). On
        Android they arrive as messages to the push handle.

        Raises:
            ValueError: If push is off or the opt-ins lack a handle or key.
            NotFoundError: If the device ID belongs to another user or tenant.
        """
        self.organizations.require_membership(user, org_id)
        _validate_registration(data, push_enabled=self.push_settings.enabled)
        is_android = data.platform == "android"
        live = data.live_activities_enabled and (is_android or bool(data.activity_key))
        enabled = data.notifications_enabled or live
        is_pushed_to = data.notifications_enabled or (live and is_android)
        handle = data.push_handle if is_pushed_to else ""
        start = data.remote_start_handle if live else ""
        activity_secret = data.activity_auth_secret if live else ""
        registration = DeviceRegistration(
            device_id=device_id,
            user_id=user.id,
            org_id=org_id,
            platform=data.platform,
            notifications_enabled=data.notifications_enabled,
            live_activities_enabled=live,
            encrypted_push_handle=encrypt_value(handle) if handle else "",
            push_handle_hash=hash_token(data.push_handle) if data.push_handle else "",
            encryption_key=data.encryption_key if enabled else "",
            encrypted_auth_secret=encrypt_value(data.auth_secret) if enabled else "",
            auth_hash=registration_auth_hash(user),
            encrypted_activity_start_handle=encrypt_value(start) if start else "",
            activity_start_hash=hash_token(start) if start else "",
            activity_key_hash=hash_token(data.activity_key) if live else "",
            activity_encryption_key=data.activity_encryption_key if live else "",
            encrypted_activity_auth_secret=(
                encrypt_value(activity_secret) if activity_secret else ""
            ),
            login_session_id=login_session_id,
        )
        device = self.repo.register(registration, max_devices=MAX_DEVICES_PER_MEMBER)
        self.repo.request_activity([device.id], timezone.now())
        return device

    def register_activity(
        self, device_id: uuid.UUID, key: str, data: ActivityRegistrationIn
    ) -> None:
        """Bind the Live Activity the device shows, or none, for its native code.

        The app reports in the background too, so the device's activity key
        stands in for the user's session. A new activity is pushed the current
        runs at once. "None" does not count while a push-to-start may still
        arrive, unless the user swiped the activity away.

        Raises:
            AuthenticationError: If the key does not match the device (one
                with Live Activities off has none) or its user is no longer
                a member of its organization.
        """
        device = self.repo.current_device(device_id)
        if (
            device is None
            or not device.activity_key_hash
            or not verify_token(key, device.activity_key_hash)
            or self.organizations.get_active_membership(
                device.user_id, device.organization_id
            )
            is None
        ):
            raise AuthenticationError("This device cannot report Live Activities")
        now = timezone.now()
        if data.push_handle:
            handle_hash = hash_token(data.push_handle)
            if handle_hash == device.activity_handle_hash:
                return
            # Reported for the first time, or begun by a push-to-start.
            pushed_at = None if is_shown(device) else device.activity_started_at
            self.repo.show_activity(
                device,
                encrypted_handle=encrypt_value(data.push_handle),
                handle_hash=handle_hash,
                started_at=min(data.started_at or pushed_at or now, now),
                timestamp=_start_timestamp(data.started_at, now),
            )
        elif data.dismissed and (is_shown(device) or _is_unheard_of(device, data)):
            self.repo.hide_activity(device, is_dismissed=True)
        elif is_known(device) and not start_may_arrive(device, now):
            self.repo.hide_activity(device, is_dismissed=False)
        else:
            return
        self.repo.request_activity([device.id], now)

    def unregister(self, user: User, org_id: uuid.UUID, device_id: uuid.UUID) -> None:
        """Revoke this installation, even after organization membership removal."""
        # Device ownership suffices for deletion; membership is intentionally not
        # required so a removed member can still revoke their own installation.
        try:
            device = self.repo.device(device_id, user.id, org_id)
        except NotFoundError:
            return
        self.repo.remove(device)

    def snapshot(
        self, user: User, org_id: uuid.UUID, device_id: uuid.UUID
    ) -> dict[str, Any]:
        """Hydrate the Live Activity after reconnect and foreground activation."""
        self.organizations.require_membership(user, org_id)
        device = self.repo.device(device_id, user.id, org_id)
        state = read_state(
            self.activity, device, timezone.now(), linger=is_shown(device)
        )
        return activity_snapshot(device, state)


def _start_timestamp(started_at: datetime | None, now: datetime) -> int:
    """Return the Unix second of an activity's start by the phone's clock."""
    if started_at is None:
        return 0
    return int(min(started_at, now + ACTIVITY_CLOCK_SKEW).timestamp())


def _is_unheard_of(device: MobileDevice, data: ActivityRegistrationIn) -> bool:
    """Whether the activity began with the last push or after it.

    The user swiped it away before the app could report it. The app also calls
    one dismissed that this server ended itself while the app was closed; it
    says nothing about a push-to-start sent since.
    """
    started_at = data.started_at
    return started_at is not None and (
        started_at.timestamp() >= device.activity_timestamp
    )


def _validate_registration(data: DeviceRegistrationIn, *, push_enabled: bool) -> None:
    """Refuse opt-ins this server or the registration cannot serve.

    Raises:
        ValueError: If push is off or the opt-ins lack a handle or key.
    """
    enabled = data.notifications_enabled or data.live_activities_enabled
    if enabled and not push_enabled:
        raise ValueError("Mobile notifications are turned off on this server")
    needs_handle = data.notifications_enabled or (
        data.live_activities_enabled and data.platform == "android"
    )
    if needs_handle and not data.push_handle:
        raise ValueError("A push handle is required to enable notifications")
    if enabled and not (data.encryption_key and data.auth_secret):
        raise ValueError("An encryption key is required to enable notifications")
    if bool(data.activity_encryption_key) != bool(data.activity_auth_secret):
        raise ValueError("A Live Activity's encryption key needs its auth secret")
