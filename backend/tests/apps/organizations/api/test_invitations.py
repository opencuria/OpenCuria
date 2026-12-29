"""Invited people check a link, then join with their account or create one."""

from __future__ import annotations

from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import User
from apps.organizations.api import invitations as invitations_api
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.services.invitations import InvitationService
from tests.apps.accounts.factories import create_user
from tests.apps.organizations.factories import add_member, bearer, create_organization
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(invitations_api)

PASSWORD = "a-strong-passphrase-42"


@pytest.fixture(autouse=True)
def _instance(settings: Settings):
    settings.PUBLIC_URL = "https://opencuria.test"
    settings.SMTP_HOST = ""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def org() -> Organization:
    return create_organization("Acme")


@pytest.fixture
def token(org: Organization) -> str:
    admin = add_member(org, "admin@example.com", MembershipRole.ADMIN, first_name="Ada")
    issued = InvitationService().invite(admin, org.id, "pat@example.com", "member")
    return issued.url.rsplit("/invite/", 1)[1]


def post(path: str, body: dict[str, Any], headers: dict[str, str] | None = None):
    return Client().post(
        f"/api/v1/invitations/{path}",
        data=body,
        content_type="application/json",
        headers=headers or {},
    )


def test_a_link_previews_the_organization_and_the_next_step(token: str) -> None:
    response = post("preview/", {"token": token})

    assert response.status_code == 200
    body = response.json()
    assert {k: body[k] for k in body if k != "expires_at"} == {
        "organization_name": "Acme",
        "email": "pat@example.com",
        "role": "member",
        "invited_by": "Ada",
        "account_exists": False,
    }


def test_unknown_links_are_not_found(token: str) -> None:
    response = post("preview/", {"token": token + "x"})

    assert (response.status_code, response.json()["code"]) == (404, "link_invalid")


def test_new_people_create_their_account_join_and_are_signed_in(
    org: Organization, token: str
) -> None:
    response = post(
        "register/",
        {"token": token, "first_name": "Pat", "last_name": "Doe", "password": PASSWORD},
    )

    assert response.status_code == 201
    pat = User.objects.get(email="pat@example.com")
    assert Membership.objects.filter(user=pat, organization=org).exists()
    signed_in = DjangoJWTBackend().validate_access_token(
        response.json()["access_token"]
    )
    assert signed_in.user == pat
    reused = post("register/", {"token": token, "password": PASSWORD})
    assert (reused.status_code, reused.json()["code"]) == (404, "link_invalid")


def test_registering_an_existing_address_or_a_weak_password_fails(
    token: str,
) -> None:
    weak = post("register/", {"token": token, "password": "abc"})
    create_user(email="pat@example.com", password="whatever-pass-1")
    taken = post("register/", {"token": token, "password": PASSWORD})

    assert (weak.status_code, weak.json()["code"]) == (400, "invalid_request")
    assert (taken.status_code, taken.json()["code"]) == (409, "account_exists")


def test_signed_in_accounts_of_the_address_accept(
    org: Organization, token: str
) -> None:
    pat = create_user(email="pat@example.com", password="whatever-pass-1")

    response = post("accept/", {"token": token}, bearer(pat))

    assert response.status_code == 200
    organization = response.json()["organization"]
    assert (organization["id"], organization["name"], organization["role"]) == (
        str(org.id),
        "Acme",
        "member",
    )


def test_other_accounts_and_anonymous_callers_cannot_accept(token: str) -> None:
    eve = create_user(email="eve@example.com", password="whatever-pass-1")

    other = post("accept/", {"token": token}, bearer(eve))
    anonymous = post("accept/", {"token": token})
    unknown = post("accept/", {"token": "unknown"}, bearer(eve))

    assert other.status_code == 403
    assert anonymous.status_code == 401
    assert (unknown.status_code, unknown.json()["code"]) == (404, "link_invalid")
