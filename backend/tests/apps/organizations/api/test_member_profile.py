"""Characterize the membership-aware profile exposed at the auth URL."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import APIKey, User
from apps.organizations.api import member_profile as member_profile_api
from apps.organizations.models import Membership, MembershipRole, Organization
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user
from tests.support.routes import served_by

PROFILE_URL = "/api/v1/auth/me/"

pytestmark = pytest.mark.django_db
served = served_by(member_profile_api)


@pytest.fixture
def user() -> User:
    return create_user(
        email="member-profile@example.com", first_name="Member", last_name="Profile"
    )


@pytest.fixture(params=["jwt", "api-key-bearer", "api-key-header"])
def auth_headers(request: pytest.FixtureRequest, user: User) -> dict[str, str]:
    if request.param == "jwt":
        token = DjangoJWTBackend().generate_tokens(user).access_token
        return {"Authorization": f"Bearer {token}"}

    token = f"kai_{generate_api_token()}"
    APIKey.objects.create(
        user=user,
        name="Profile reader",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[],
    )
    if request.param == "api-key-bearer":
        return {"Authorization": f"Bearer {token}"}
    return {"X-API-Key": token}


def test_profile_returns_only_own_memberships_in_existing_order(
    client: Client, user: User, auth_headers: dict[str, str]
) -> None:
    admin_org = Organization.objects.create(name="Admin org", slug="admin-org")
    member_org = Organization.objects.create(name="Member org", slug="member-org")
    Membership.objects.create(
        user=user, organization=admin_org, role=MembershipRole.ADMIN
    )
    Membership.objects.create(
        user=user, organization=member_org, role=MembershipRole.MEMBER
    )
    other_user = create_user(email="other-profile@example.com")
    hidden_org = Organization.objects.create(name="Hidden org", slug="hidden-org")
    Membership.objects.create(user=other_user, organization=hidden_org)

    response = client.get(PROFILE_URL, headers=auth_headers)

    assert response.status_code == 200
    profile = response.json()
    organizations = profile.pop("organizations")
    assert profile == {
        "id": user.id,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_instance_admin": False,
        "has_password": False,
    }
    assert len(organizations) == 2
    for actual, org, role in zip(
        organizations,
        [member_org, admin_org],
        [MembershipRole.MEMBER, MembershipRole.ADMIN],
        strict=True,
    ):
        assert parse_datetime(actual.pop("created_at")) == org.created_at.replace(
            microsecond=org.created_at.microsecond // 1000 * 1000
        )
        assert actual == {
            "id": str(org.id),
            "name": org.name,
            "slug": org.slug,
            "role": role,
        }


def test_profile_without_memberships(
    client: Client, user: User, auth_headers: dict[str, str]
) -> None:
    response = client.get(PROFILE_URL, headers=auth_headers)

    assert response.status_code == 200
    assert response.json() == {
        "id": user.id,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_instance_admin": False,
        "has_password": False,
        "organizations": [],
    }


@pytest.mark.parametrize("password", ["a-local-password", None])
def test_profile_tells_whether_the_account_has_a_password(
    client: Client, password: str | None
) -> None:
    user = create_user(email="sso-or-not@example.com", password=password)
    token = DjangoJWTBackend().generate_tokens(user).access_token

    response = client.get(PROFILE_URL, headers={"Authorization": f"Bearer {token}"})

    assert response.json()["has_password"] is (password is not None)


def test_users_rename_themselves_but_keep_their_email(
    client: Client, user: User
) -> None:
    org = Organization.objects.create(name="Org", slug="org")
    Membership.objects.create(user=user, organization=org)
    token = DjangoJWTBackend().generate_tokens(user).access_token
    headers = {"Authorization": f"Bearer {token}"}

    response = client.patch(
        PROFILE_URL,
        data={"first_name": "  Ada ", "email": "taken@example.com"},
        content_type="application/json",
        headers=headers,
    )

    assert response.status_code == 200
    profile = response.json()
    assert (profile["first_name"], profile["last_name"]) == ("Ada", "Profile")
    assert profile["email"] == "member-profile@example.com"
    assert [o["slug"] for o in profile["organizations"]] == ["org"]
    user.refresh_from_db()
    assert (user.first_name, user.last_name, user.email) == (
        "Ada",
        "Profile",
        "member-profile@example.com",
    )

    response = client.patch(
        PROFILE_URL,
        data={"last_name": ""},
        content_type="application/json",
        headers=headers,
    )
    assert response.json()["last_name"] == ""


def test_renames_are_validated_and_need_a_login(client: Client, user: User) -> None:
    token = DjangoJWTBackend().generate_tokens(user).access_token
    too_long = client.patch(
        PROFILE_URL,
        data={"first_name": "x" * 151},
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert too_long.status_code == 422
    api_key = f"kai_{generate_api_token()}"
    APIKey.objects.create(
        user=user,
        name="Profile writer",
        key_hash=hash_token(api_key),
        key_prefix=api_key[:12],
        permissions=[],
    )

    by_key = client.patch(
        PROFILE_URL,
        data={"first_name": "Key"},
        content_type="application/json",
        headers={"X-API-Key": api_key},
    )

    assert by_key.status_code == 401
    user.refresh_from_db()
    assert user.first_name == "Member"


@pytest.mark.parametrize("superuser", [True, False])
def test_profile_names_superusers_instance_admins(
    client: Client, superuser: bool
) -> None:
    user = create_user(email="root@example.com", is_superuser=superuser)
    token = DjangoJWTBackend().generate_tokens(user).access_token

    response = client.get(PROFILE_URL, headers={"Authorization": f"Bearer {token}"})

    assert response.json()["is_instance_admin"] is superuser


@pytest.mark.parametrize(
    "case", ["missing", "invalid-jwt", "revoked-key", "expired-key"]
)
def test_profile_rejects_invalid_authentication(
    client: Client, user: User, case: str
) -> None:
    headers = {}
    if case == "invalid-jwt":
        headers = {"Authorization": "Bearer invalid-jwt"}
    elif case in {"revoked-key", "expired-key"}:
        token = f"kai_{generate_api_token()}"
        APIKey.objects.create(
            user=user,
            name="Unusable profile key",
            key_hash=hash_token(token),
            key_prefix=token[:12],
            is_active=case != "revoked-key",
            expires_at=(
                timezone.now() - timedelta(minutes=1) if case == "expired-key" else None
            ),
        )
        headers = {"X-API-Key": token}

    response = client.get(PROFILE_URL, headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}


def test_profile_preserves_url_name_and_openapi_contract(client: Client) -> None:
    assert reverse("api:me") == PROFILE_URL
    schema = client.get("/api/v1/openapi.json").json()
    operations = schema["paths"][PROFILE_URL]
    assert operations["patch"]["security"] == [{"JWTAuth": []}]
    assert {"get": operations["get"]} == {
        "get": {
            "operationId": "apps_accounts_api_me",
            "summary": "Get current user",
            "parameters": [],
            "responses": {
                "200": {
                    "description": "OK",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/UserWithOrgsOut"}
                        }
                    },
                }
            },
            "description": (
                "Return the authenticated user's profile with organization memberships."
            ),
            "tags": ["auth"],
            "security": [{"JWTAuth": []}, {"APIKeyBearer": []}, {"APIKeyInHeader": []}],
        }
    }
