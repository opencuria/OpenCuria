"""Account refresh leases: one owner at a time, fenced by generation and expiry."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.models.provider_accounts import ProviderRefreshLease
from apps.harness.repositories.provider_refresh import ProviderRefreshRepository

pytestmark = pytest.mark.django_db

leases = ProviderRefreshRepository


@pytest.fixture
def account_id(provider_account_factory) -> uuid.UUID:
    return uuid.UUID(str(provider_account_factory().id))


def test_one_claim_at_a_time_until_released(account_id):
    with leases.locked():
        first = leases.claim(account_id, 60)
        assert first is not None
        assert leases.claim(account_id, 60) is None
    owner, generation = first
    assert leases.owns(account_id, owner, generation)
    leases.release(account_id, owner, generation)
    assert not leases.owns(account_id, owner, generation)
    with leases.locked():
        second = leases.claim(account_id, 60)
    assert second is not None
    assert second[1] == generation + 1


def test_an_expired_lease_can_be_taken_over_and_the_old_owner_is_fenced(account_id):
    with leases.locked():
        stale = leases.claim(account_id, 60)
    assert stale is not None
    ProviderRefreshLease.objects.filter(account_id=account_id).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert not leases.owns(account_id, *stale)
    with leases.locked():
        fresh = leases.claim(account_id, 60)
    assert fresh is not None
    leases.release(account_id, *stale)
    assert leases.owns(account_id, *fresh)
