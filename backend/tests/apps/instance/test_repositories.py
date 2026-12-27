"""The daily check is claimed once, whoever asks for it."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from django.db import connection

from apps.instance.models import InstanceUpdateCheck
from apps.instance.repositories import UpdateCheckRepository

NOW = datetime(2026, 12, 25, 12, tzinfo=UTC)
pytestmark = pytest.mark.django_db


def test_without_a_row_the_defaults_apply() -> None:
    check = UpdateCheckRepository.get()

    assert (check.is_enabled, check.checked_at, check.newest_version) == (
        True,
        None,
        "",
    )
    assert not InstanceUpdateCheck.objects.exists()


def test_a_claimed_check_is_not_claimed_again() -> None:
    check = UpdateCheckRepository.get()

    assert UpdateCheckRepository.claim(check, NOW)
    assert not UpdateCheckRepository.claim(check, NOW)
    assert UpdateCheckRepository.get().checked_at == NOW


def test_a_check_switched_off_meanwhile_is_not_claimed() -> None:
    check = UpdateCheckRepository.get()
    UpdateCheckRepository.set_enabled(enabled=False)

    assert not UpdateCheckRepository.claim(check, NOW)


@pytest.mark.django_db(transaction=True)
def test_only_one_of_several_processes_asks() -> None:
    """Two releases run side by side during an update; both see the check due."""
    together = Barrier(4)

    def claim() -> bool:
        try:
            check = UpdateCheckRepository.get()
            together.wait(timeout=10)
            return UpdateCheckRepository.claim(check, NOW)
        finally:
            connection.close()

    with ThreadPoolExecutor(4) as pool:
        claims = [pool.submit(claim) for _ in range(4)]
        results = [claimed.result(timeout=20) for claimed in claims]

    assert sorted(results) == [False, False, False, True]
