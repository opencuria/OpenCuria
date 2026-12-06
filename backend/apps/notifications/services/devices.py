"""Mobile device registration: opt-ins, proxy handles and device keys."""

from __future__ import annotations

import uuid
from typing import Any

from apps.accounts.models import User
from apps.harness.sessions.activity import ConversationActivityService
from apps.notifications.configuration import PushSettings, get_push_settings
from apps.notifications.models import MobileDevice
from apps.notifications.policy import MAX_DEVICES_PER_MEMBER, registration_auth_hash
from apps.notifications.repositories import DeviceRegistration, NotificationRepository
from apps.notifications.schemas import ActivityRegistrationIn, DeviceRegistrationIn
from apps.notifications.services.messages import current_snapshot
from apps.notifications.services.outbox import activity_refresh
from apps.organizations.services import OrganizationService
from common.exceptions import NotFoundError
from common.utils import encrypt_value, hash_token


class NotificationService:
    """Members register their own installations; nothing here sends."""

    def __init__(
        self,
        *,
        repository: type[NotificationRepository] | None = None,
        activity: ConversationActivityService | None = None,
        organizations: OrganizationService | None = None,
    ) -> None:
        self.repo = repository or NotificationRepository
        self.activity = activity or ConversationActivityService()
        self.organizations = organizations or OrganizationService()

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

        Raises:
            ValueError: If push is off or the opt-ins lack a handle or key.
            NotFoundError: If the device ID belongs to another user or tenant.
        """
        self.organizations.require_membership(user, org_id)
        enabled = data.notifications_enabled or data.live_activities_enabled
        if enabled and not self.push_settings.enabled:
            raise ValueError("Mobile notifications are turned off on this server")
        if data.live_activities_enabled and data.platform != "ios":
            raise ValueError("Live Activities are only available on iOS")
        if data.notifications_enabled and not data.push_handle:
            raise ValueError("A push handle is required to enable notifications")
        if enabled and not (data.encryption_key and data.auth_secret):
            raise ValueError("An encryption key is required to enable notifications")
        handle = data.push_handle if data.notifications_enabled else ""
        registration = DeviceRegistration(
            device_id=device_id,
            user_id=user.id,
            org_id=org_id,
            platform=data.platform,
            notifications_enabled=data.notifications_enabled,
            live_activities_enabled=data.live_activities_enabled,
            encrypted_push_handle=encrypt_value(handle) if handle else "",
            push_handle_hash=hash_token(data.push_handle) if data.push_handle else "",
            encryption_key=data.encryption_key if enabled else "",
            encrypted_auth_secret=encrypt_value(data.auth_secret) if enabled else "",
            auth_hash=registration_auth_hash(user),
        )
        return self.repo.register(registration, max_devices=MAX_DEVICES_PER_MEMBER)

    def register_activity(
        self,
        user: User,
        org_id: uuid.UUID,
        device_id: uuid.UUID,
        data: ActivityRegistrationIn,
    ) -> None:
        """Bind an ActivityKit token's handle and reconcile the activity at once."""
        self.organizations.require_membership(user, org_id)
        device = self.repo.device(device_id, user.id, org_id)
        if device.platform != "ios" or not device.live_activities_enabled:
            raise ValueError("Live Activities are disabled for this device")
        self.repo.update_activity(device, encrypt_value(data.push_handle))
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
