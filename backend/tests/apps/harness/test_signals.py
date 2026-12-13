"""Deleting an account owner or a membership revokes the dependent provider turns."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from apps.harness import signals
from apps.organizations.models import Membership
from tests.apps.runners.factories import create_member, create_org, create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def revocations(monkeypatch) -> tuple[Mock, Mock]:
    owner, member = Mock(), Mock()
    monkeypatch.setattr(signals, "revoke_deleted_owner_turns", owner)
    monkeypatch.setattr(signals, "revoke_removed_member_turns", member)
    return owner, member


def test_deleting_a_user_revokes_the_turns_of_their_accounts(revocations):
    owner, _ = revocations
    user = create_user()
    user_id = user.pk
    user.delete()
    owner.assert_called_once_with(user_id, using="default")


def test_removing_a_membership_revokes_the_members_organization_turns(revocations):
    _, member = revocations
    organization = create_org()
    user = create_member(organization)
    Membership.objects.get(user=user, organization=organization).delete()
    member.assert_called_once_with(organization.id, user.id, using="default")


def test_connecting_twice_registers_each_hook_once(revocations):
    owner, _ = revocations
    signals.connect()
    signals.connect()
    create_user().delete()
    assert owner.call_count == 1
