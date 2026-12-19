"""Tests for the stores the notification services share."""

from __future__ import annotations

from unittest.mock import Mock

from apps.harness.sessions.activity import ConversationActivityService
from apps.notifications.repositories import NotificationRepository
from apps.notifications.services.stores import NotificationStores
from apps.organizations.services.organizations import OrganizationService


def test_the_default_stores_are_the_real_ones() -> None:
    """Production services read rows, chat activity and members for real."""
    stores = NotificationStores()

    assert stores.repo is NotificationRepository
    assert isinstance(stores.activity, ConversationActivityService)
    assert isinstance(stores.organizations, OrganizationService)


class _Repository(NotificationRepository):
    """A replacement repository a test injects."""


def test_each_store_can_be_replaced() -> None:
    """Tests inject doubles store by store."""
    activity = Mock(spec=ConversationActivityService)

    stores = NotificationStores(repository=_Repository, activity=activity)

    assert stores.repo is _Repository
    assert stores.activity is activity
    assert isinstance(stores.organizations, OrganizationService)
