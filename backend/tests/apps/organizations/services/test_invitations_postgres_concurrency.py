"""Invitation links on PostgreSQL: row-locked while used, so each joins once."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.accounts.models import User
from apps.organizations.models import (
    Invitation,
    Membership,
    MembershipRole,
    Organization,
)
from apps.organizations.repositories import InvitationRepository
from apps.organizations.services.invitations import InvitationService
from common.exceptions import LinkInvalidError
from common.utils import hash_token
from tests.apps.accounts.factories import create_user
from tests.apps.organizations.factories import add_member, create_organization
from tests.support.row_locks import race_behind_lock

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="Invitation row locks require PostgreSQL",
    ),
]

PASSWORD = "a-strong-passphrase-42"


@pytest.fixture(autouse=True)
def _public_url(settings: Settings) -> None:
    settings.PUBLIC_URL = "https://opencuria.test"
    settings.SMTP_HOST = ""


@pytest.fixture
def org() -> Organization:
    return create_organization("Acme")


@pytest.fixture
def admin(org: Organization) -> User:
    return add_member(org, "admin@example.com", MembershipRole.ADMIN)


def invite(admin: User, org: Organization, email: str, role: str) -> str:
    """Invite *email* and return the token of its link."""
    issued = InvitationService().invite(admin, org.id, email, role)
    return issued.url.removeprefix("https://opencuria.test/invite/")


@pytest.fixture
def token(org: Organization, admin: User) -> str:
    return invite(admin, org, "pat@example.com", "admin")


def lock_link(token: str) -> None:
    """Row-lock the link's invitation like accepting and registering do."""
    locked = InvitationRepository.get_by_token_hash(hash_token(token), lock=True)
    assert locked is not None


def outcome(use: Callable[[], object]) -> Callable[[], str]:
    """Tell whether using the link joined or found it used up."""

    def run() -> str:
        try:
            use()
        except LinkInvalidError:
            return "link_invalid"
        return "joined"

    return run


def test_registering_twice_at_once_creates_one_account(
    org: Organization, token: str
) -> None:
    register = outcome(
        partial(
            InvitationService().register,
            token,
            first_name="Pat",
            last_name="Doe",
            password=PASSWORD,
        )
    )

    results = race_behind_lock(partial(lock_link, token), [register, register])

    assert sorted(results) == ["joined", "link_invalid"]
    pat = User.objects.get(email="pat@example.com")
    assert Membership.objects.get(user=pat, organization=org).role == "admin"
    assert not Invitation.objects.exists()


def test_accepting_twice_at_once_adds_one_membership(
    org: Organization, token: str
) -> None:
    pat = create_user(email="pat@example.com", password="whatever-pass-1")
    accept = outcome(partial(InvitationService().accept, pat, token))

    results = race_behind_lock(partial(lock_link, token), [accept, accept])

    assert sorted(results) == ["joined", "link_invalid"]
    assert Membership.objects.get(user=pat, organization=org).role == "admin"
    assert not Invitation.objects.exists()


def test_links_of_deleted_inviters_still_register_and_accept(
    org: Organization, admin: User
) -> None:
    """Without an inviter, the outer join to it is NULL and the lock still holds."""
    tokens = [
        invite(admin, org, email, "member")
        for email in ("pat@example.com", "sam@example.com")
    ]
    admin.delete()
    assert not Invitation.objects.filter(invited_by__isnull=False).exists()
    sam = create_user(email="sam@example.com", password="whatever-pass-1")

    pat = InvitationService().register(
        tokens[0], first_name="Pat", last_name="", password=PASSWORD
    )
    InvitationService().accept(sam, tokens[1])

    members = Membership.objects.filter(organization=org, role="member")
    assert {m.user_id for m in members} == {pat.id, sam.id}
    assert not Invitation.objects.exists()
