"""Mobile device registration: opt-ins, proxy handles and device keys."""

from __future__ import annotations

import uuid
from typing import Any

from django.utils import timezone

from apps.accounts.models import User
from apps.notifications.configuration import PushSettings, get_push_settings
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    MAX_DEVICES_PER_MEMBER,
    registration_auth_hash,
    start_may_arrive,
)
from apps.notifications.repositories import DeviceRegistration
from apps.notifications.schemas import ActivityRegistrationIn, DeviceRegistrationIn
from apps.notifications.services.messages import current_snapshot
from apps.notifications.services.outbox import activity_refresh
from apps.notifications.services.stores import NotificationStores
from common.exceptions import AuthenticationError, NotFoundError
from common.utils import decrypt_value, encrypt_value, hash_token, verify_token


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
    ) -> MobileDevice:
        """Save opt-ins without granting access to another user's runs.

        Live Activities stay off without the activity key the app reports
        them with (apps before it keep their notifications). A registration
        with a push-to-start handle but no shown activity has one started if
        a run is going.

        Raises:
            ValueError: If push is off or the opt-ins lack a handle or key.
            NotFoundError: If the device ID belongs to another user or tenant.
        """
        self.organizations.require_membership(user, org_id)
        _validate_registration(data, push_enabled=self.push_settings.enabled)
        live = data.live_activities_enabled and bool(data.activity_key)
        enabled = data.notifications_enabled or live
        handle = data.push_handle if data.notifications_enabled else ""
        start = data.activity_start_handle if live else ""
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
        )
        device = self.repo.register(registration, max_devices=MAX_DEVICES_PER_MEMBER)
        if (
            device.encrypted_activity_start_handle
            and not device.encrypted_activity_handle
        ):
            self.repo.enqueue_reconcile(device, activity_refresh(device))
        return device

    def register_activity(
        self, device_id: uuid.UUID, key: str, data: ActivityRegistrationIn
    ) -> None:
        """Bind the Live Activity the device shows, or none, for its native code.

        The app reports in the background too, so the device's activity key
        stands in for the user's session. A new activity is pushed the current
        rows at once; with none shown, a going run starts one. A push-to-start
        that can still arrive is waited for.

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
        encrypted = device.encrypted_activity_handle
        shown = decrypt_value(encrypted) if encrypted else ""
        now = timezone.now()
        started_at = device.activity_started_at
        if data.push_handle:
            if data.push_handle == shown:
                return
            # The activity a push-to-start began, or one that started now.
            start = started_at if started_at and not shown else now
            self.repo.update_activity(device, encrypt_value(data.push_handle), start)
        elif shown or (started_at and not start_may_arrive(started_at, now)):
            self.repo.update_activity(device, "", None)
        else:
            return
        self.repo.enqueue_reconcile(device, activity_refresh(device))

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
        return current_snapshot(self.activity, device)


def _validate_registration(data: DeviceRegistrationIn, *, push_enabled: bool) -> None:
    """Refuse opt-ins this server or the registration cannot serve.

    Raises:
        ValueError: If push is off or the opt-ins lack a handle or key.
    """
    enabled = data.notifications_enabled or data.live_activities_enabled
    if enabled and not push_enabled:
        raise ValueError("Mobile notifications are turned off on this server")
    if data.live_activities_enabled and data.platform != "ios":
        raise ValueError("Live Activities are only available on iOS")
    if data.notifications_enabled and not data.push_handle:
        raise ValueError("A push handle is required to enable notifications")
    if enabled and not (data.encryption_key and data.auth_secret):
        raise ValueError("An encryption key is required to enable notifications")
