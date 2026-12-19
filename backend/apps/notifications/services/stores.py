"""The stores every notification service reads and writes."""

from __future__ import annotations

from apps.harness.sessions.activity import ConversationActivityService
from apps.notifications.repositories import NotificationRepository
from apps.organizations.services.organizations import OrganizationService


class NotificationStores:
    """Base of the notification services: their rows, chat activity, members.

    Each store can be replaced (tests inject doubles); the defaults are the
    real ones.
    """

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
