"""Tests for the accounts models: the email-keyed user manager and API keys."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import (
    APIKey,
    APIKeyPermission,
    LoginSession,
    SsoIdentity,
    User,
    UserManager,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def manager() -> UserManager:
    """The email-keyed manager the User model is created through."""
    objects = User.objects
    assert isinstance(objects, UserManager)
    return objects


@pytest.mark.parametrize("email", ["", None])
def test_create_user_requires_an_email(manager: UserManager, email: str | None) -> None:
    """Email is the login field; an account without one is refused."""
    with pytest.raises(ValueError, match=r"^Email is required$"):
        manager.create_user(username="name", email=email, password="pw")

    assert not User.objects.filter(username="name").exists()


def test_create_user_normalizes_the_domain_and_defaults_the_username(
    manager: UserManager,
) -> None:
    """The domain part is lower-cased; username falls back to the email."""
    user = manager.create_user(email="Ada@Example.COM", password="pw")

    assert user.email == "Ada@example.com"
    assert user.username == "Ada@example.com"
    assert user.check_password("pw")
    assert not user.is_staff
    assert not user.is_superuser
    assert str(user) == "Ada@example.com"


def test_create_user_keeps_an_explicit_username() -> None:
    """A given username is not replaced by the email."""
    user = User.objects.create_user(username="ada", email="ada@example.com")

    assert user.username == "ada"
    assert not user.has_usable_password()


def test_create_superuser_grants_staff_and_superuser(manager: UserManager) -> None:
    """Superusers get both flags unless the caller overrides them."""
    admin = manager.create_superuser(email="root@example.com", password="pw")
    limited = manager.create_superuser(
        email="limited@example.com", password="pw", is_staff=False
    )

    named = manager.create_superuser(
        username="root", email="named@example.com", password="secret"
    )

    assert admin.is_staff
    assert admin.is_superuser
    assert admin.check_password("pw")
    assert not limited.is_staff
    assert limited.is_superuser
    assert named.username == "root"
    assert named.check_password("secret")


def _key(permissions: list[str]) -> APIKey:
    email = f"{len(permissions)}@keys.example.com"
    user = User.objects.create_user(username=email, email=email)
    return APIKey.objects.create(
        user=user,
        name="Deploy",
        key_hash=str(len(permissions)) * 64,
        key_prefix="kai_abcdefgh",
        permissions=permissions,
    )


def test_api_key_permissions_are_an_explicit_allowlist() -> None:
    """Only listed permissions are granted, by enum member or string value."""
    key = _key([APIKeyPermission.WORKSPACES_READ.value])

    assert key.has_permission(APIKeyPermission.WORKSPACES_READ)
    assert key.has_permission("workspaces:read")
    assert not key.has_permission(APIKeyPermission.WORKSPACES_CREATE)
    assert not key.has_permission("workspaces")


def test_an_empty_allowlist_grants_nothing() -> None:
    """A key with no permissions passes no permission check."""
    key = _key([])

    assert not any(key.has_permission(value) for value in APIKeyPermission)


def test_all_values_lists_every_permission_string() -> None:
    """The full allowlist is the string value of every member."""
    values = APIKeyPermission.all_values()

    assert values == [permission.value for permission in APIKeyPermission]
    assert "harness:run" in values
    assert len(set(values)) == len(values)


def test_string_forms_identify_without_secrets() -> None:
    """Keys show their name and prefix, identities their issuer and subject."""
    key = _key(["workspaces:read"])
    identity = SsoIdentity(user=key.user, issuer="https://idp", subject="sub-1")

    assert str(key) == "Deploy (kai_abcdefgh...)"
    assert key.key_hash not in str(key)
    assert str(identity) == "https://idp sub-1"


def test_a_session_is_over_the_moment_it_expires() -> None:
    user = User.objects.create_user(username="ada", email="ada@example.com")
    end = timezone.now()
    session = LoginSession(
        user=user, auth_hash=user.get_session_auth_hash(), expires_at=end
    )

    assert session.is_live(end - timedelta(microseconds=1))
    assert not session.is_live(end)
