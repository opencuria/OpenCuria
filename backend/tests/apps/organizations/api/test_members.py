"""Admins manage members and invitations over REST; API keys and members cannot."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.core import mail as django_mail
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts.models import APIKey, User
from apps.organizations.api import members as members_api
from apps.organizations.models import (
    Invitation,
    Membership,
    MembershipRole,
    Organization,
)
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user
from tests.apps.organizations.factories import add_member, bearer, create_organization
from tests.support.mail import enable_email
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(members_api)


@pytest.fixture(autouse=True)
def _instance(settings: Settings) -> None:
    settings.PUBLIC_URL = "https://opencuria.test"
    settings.SMTP_HOST = ""


@pytest.fixture
def org() -> Organization:
    return create_organization("Acme")


@pytest.fixture
def admin(org: Organization) -> User:
    return add_member(org, "admin@example.com", MembershipRole.ADMIN, first_name="Ada")


@pytest.fixture
def member(org: Organization) -> User:
    return add_member(org, "member@example.com", first_name="Bob")


def call(method: str, path: str, user: User, body: dict[str, Any] | None = None) -> Any:
    client = Client()
    send = getattr(client, method)
    kwargs: dict[str, Any] = {"headers": bearer(user)}
    if body is not None:
        kwargs |= {"data": body, "content_type": "application/json"}
    return send(f"/api/v1/organizations/{path}", **kwargs)


def test_admins_list_members_with_role_status_and_sign_in_method(
    org: Organization, admin: User, member: User
) -> None:
    sso = create_user(email="sso@example.com", first_name="Sam")
    Membership.objects.create(user=sso, organization=org)

    response = call("get", f"{org.id}/members/", admin)

    assert response.status_code == 200
    rows = {
        row["email"]: (row["role"], row["is_active"], row["has_password"])
        for row in response.json()
    }
    assert rows == {
        "admin@example.com": ("admin", True, True),
        "member@example.com": ("member", True, True),
        "sso@example.com": ("member", True, False),
    }


def test_members_and_api_keys_cannot_manage_members(
    org: Organization, admin: User, member: User
) -> None:
    token = generate_api_token()
    APIKey.objects.create(
        user=admin,
        name="all",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[],
    )

    as_member = call("get", f"{org.id}/members/", member)
    with_key = Client().get(
        f"/api/v1/organizations/{org.id}/members/",
        headers={"Authorization": f"Bearer {token}"},
    )
    unknown = call("get", f"{uuid.uuid4()}/members/", admin)

    assert as_member.status_code == 403
    assert with_key.status_code == 401
    assert unknown.status_code == 404


def test_admins_change_roles_and_remove_others_but_not_themselves(
    org: Organization, admin: User, member: User
) -> None:
    promoted = call("patch", f"{org.id}/members/{member.id}/", admin, {"role": "admin"})
    own = call("patch", f"{org.id}/members/{admin.id}/", admin, {"role": "member"})
    invalid = call("patch", f"{org.id}/members/{member.id}/", admin, {"role": "x"})
    removed = call("delete", f"{org.id}/members/{member.id}/", admin)
    gone = call("delete", f"{org.id}/members/{member.id}/", admin)

    assert (promoted.status_code, promoted.json()["role"]) == (200, "admin")
    assert (own.status_code, own.json()["code"]) == (409, "own_membership")
    assert invalid.status_code == 422
    assert removed.status_code == 204
    assert gone.status_code == 404
    assert not Membership.objects.filter(user=member, organization=org).exists()


def test_admins_get_a_reset_link_for_members_they_fully_administer(
    org: Organization, admin: User, member: User
) -> None:
    response = call("post", f"{org.id}/members/{member.id}/password-reset-link/", admin)

    assert response.status_code == 200
    assert response.json()["url"].startswith("https://opencuria.test/reset-password/")

    Membership.objects.create(user=member, organization=create_organization("Other"))
    refused = call("post", f"{org.id}/members/{member.id}/password-reset-link/", admin)
    assert refused.status_code == 403


def test_invitations_return_their_link_once_and_list_without_it(
    settings: Settings,
    org: Organization,
    admin: User,
    mailoutbox: list[django_mail.EmailMessage],
) -> None:
    enable_email(settings)

    created = call(
        "post", f"{org.id}/invitations/", admin, {"email": "pat@example.com"}
    )
    listed = call("get", f"{org.id}/invitations/", admin)

    assert created.status_code == 201
    body = created.json()
    assert body["url"].startswith("https://opencuria.test/invite/")
    assert (body["email"], body["role"], body["invited_by"], body["email_sent"]) == (
        "pat@example.com",
        "member",
        "Ada",
        True,
    )
    assert len(mailoutbox) == 1
    assert listed.status_code == 200
    (row,) = listed.json()
    assert "url" not in row
    assert (row["id"], row["expired"]) == (body["id"], False)


def test_invitations_of_members_and_bad_addresses_are_refused(
    org: Organization, admin: User, member: User
) -> None:
    taken = call(
        "post", f"{org.id}/invitations/", admin, {"email": "member@example.com"}
    )
    bad = call("post", f"{org.id}/invitations/", admin, {"email": "nope"})
    as_member = call(
        "post", f"{org.id}/invitations/", member, {"email": "x@example.com"}
    )

    assert (taken.status_code, taken.json()["code"]) == (409, "already_member")
    assert (bad.status_code, bad.json()["code"]) == (400, "invalid_request")
    assert as_member.status_code == 403


def test_admins_resend_and_revoke_invitations(org: Organization, admin: User) -> None:
    created = call(
        "post",
        f"{org.id}/invitations/",
        admin,
        {"email": "pat@example.com", "role": "admin"},
    ).json()

    resent = call("post", f"{org.id}/invitations/{created['id']}/resend/", admin)
    revoked = call("delete", f"{org.id}/invitations/{created['id']}/", admin)
    missing = call("post", f"{org.id}/invitations/{created['id']}/resend/", admin)

    assert resent.status_code == 200
    assert resent.json()["url"] != created["url"]
    assert (resent.json()["role"], resent.json()["email_sent"]) == ("admin", False)
    assert revoked.status_code == 204
    assert missing.status_code == 404
    assert not Invitation.objects.exists()
