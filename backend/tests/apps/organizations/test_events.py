"""Tests for the organization lifecycle events."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from apps.organizations.events import (
    organization_created,
    publish_organization_created,
)
from apps.organizations.models import Organization

pytestmark = pytest.mark.django_db


@pytest.fixture
def received() -> Iterator[list[tuple[object, Organization]]]:
    """Connect a receiver for the duration of a test."""
    calls: list[tuple[object, Organization]] = []

    def receiver(sender: object, organization: Organization, **_: object) -> None:
        calls.append((sender, organization))

    organization_created.connect(receiver, weak=False, dispatch_uid="test-events")
    yield calls
    organization_created.disconnect(dispatch_uid="test-events")


def test_publishing_hands_the_organization_to_every_receiver(
    received: list[tuple[object, Organization]],
) -> None:
    """Receivers get the organization with Organization as the sender."""
    organization = Organization.objects.create(name="Acme", slug="acme-events")

    publish_organization_created(organization)

    assert received == [(Organization, organization)]


def test_a_failing_receiver_fails_the_publishing_call() -> None:
    """Receiver errors propagate so the creating call fails as a whole."""
    organization = Organization.objects.create(name="Acme", slug="acme-failing")

    def failing(**_: object) -> None:
        raise RuntimeError("seeding failed")

    organization_created.connect(failing, weak=False, dispatch_uid="test-failing")
    try:
        with pytest.raises(RuntimeError, match="seeding failed"):
            publish_organization_created(organization)
    finally:
        organization_created.disconnect(dispatch_uid="test-failing")
