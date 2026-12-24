"""What alerts and Live Activities have in common on their way to a device."""

from __future__ import annotations

from datetime import datetime

from asgiref.sync import sync_to_async
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.harness.sessions.activity import ConversationActivityService
from apps.notifications.configuration import get_push_settings
from apps.notifications.encryption import encrypt
from apps.notifications.models import MobileDevice
from apps.notifications.policy import (
    SIGN_OUT_GRACE,
    registration_auth_hash,
    registration_cutoff,
)
from apps.notifications.proxy import PushSender
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services import messages
from apps.notifications.services.messages import JsonObject
from apps.notifications.services.stores import NotificationStores
from apps.organizations.services.organizations import OrganizationService
from common.utils import decrypt_value

#: The phone was signed out or the user's password changed: it may be lost. Its
#: app registers again after the next sign-in.
REVOKED = "registration_revoked"


class DeviceSender(NotificationStores):
    """Base of the services that push: who may receive, and how it is sealed."""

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

    @staticmethod
    def renewable_until(device: MobileDevice) -> datetime | None:
        """Until when a phone that was just signed out may register again.

        Nothing is sent to it or taken from it before; None once that is over.
        """
        session = device.login_session
        if session is None or session.revoked_at is None:
            return None
        until = session.revoked_at + SIGN_OUT_GRACE
        return until if until > timezone.now() else None

    async def refusal(self, device: MobileDevice) -> str | None:
        """Return why the registration may no longer hear about the user's runs."""
        if not _is_signed_in(device):
            return REVOKED
        if not await sync_to_async(self._is_authorized)(device):
            return "registration_expired"
        return None

    @staticmethod
    def unreachable(device: MobileDevice) -> str | None:
        """Return why nothing can be sent at all."""
        if not get_push_settings().enabled:
            return "proxy_disabled"
        if not device.encryption_key or not device.encrypted_auth_secret:
            return "encryption_key_missing"
        return None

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

    @staticmethod
    def seal(device: MobileDevice, plaintext: JsonObject, padded_size: int) -> str:
        """Encrypt for this installation only; the proxy relays ciphertext."""
        return encrypt(
            messages.encode(plaintext),
            receiver_key=device.encryption_key,
            auth_secret=decrypt_value(device.encrypted_auth_secret),
            padded_size=padded_size,
        )


def _is_signed_in(device: MobileDevice) -> bool:
    """Whether the sign-in that registered the device still lasts."""
    session = device.login_session
    if session is not None and not session.is_live(timezone.now()):
        return False
    return constant_time_compare(device.auth_hash, registration_auth_hash(device.user))
