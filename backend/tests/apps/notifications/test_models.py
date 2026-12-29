"""Tests for the notification models: one alert per device and event."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import IntegrityError, transaction

from apps.notifications.models import PushDelivery

pytestmark = pytest.mark.django_db


def test_an_event_alerts_a_device_once(device: Any) -> None:
    """Whoever records the same event again changes nothing."""
    alert = PushDelivery.objects.create(device=device, event_key="run:1")
    PushDelivery.objects.create(device=device, event_key="run:2")

    with pytest.raises(IntegrityError), transaction.atomic():
        PushDelivery.objects.create(device=device, event_key="run:1")
    assert str(alert) == "run:1 (pending)"


def test_deliveries_go_with_their_device(device: Any) -> None:
    """Removing an installation removes its queued pushes."""
    PushDelivery.objects.create(device=device, event_key="run:2")

    device.delete()

    assert not PushDelivery.objects.exists()


def test_a_device_is_named_by_platform_and_id_only(device: Any) -> None:
    """The label never shows handles or keys."""
    assert str(device) == f"ios installation {device.id}"
