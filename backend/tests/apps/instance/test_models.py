"""What the installation remembers about its daily check."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from django.db import IntegrityError, transaction

from apps.instance.models import InstanceUpdateCheck

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("checked_at", "is_due"),
    [
        (None, True),
        (NOW - timedelta(days=1), True),
        (NOW - timedelta(hours=23, minutes=59), False),
        (NOW, False),
        # The clock was wrong at the last check.
        (NOW + timedelta(days=400), True),
    ],
)
def test_it_is_due_once_a_day(checked_at: datetime | None, is_due: bool) -> None:
    assert InstanceUpdateCheck(checked_at=checked_at).is_due(NOW) is is_due
    assert not InstanceUpdateCheck(checked_at=checked_at, is_enabled=False).is_due(NOW)


@pytest.mark.django_db
def test_there_is_only_one_row() -> None:
    check = InstanceUpdateCheck.objects.create(newest_version="1.44", checked_at=NOW)

    with pytest.raises(IntegrityError), transaction.atomic():
        InstanceUpdateCheck.objects.create(id=2)

    assert str(check) == f"InstanceUpdateCheck(1.44, {NOW})"
