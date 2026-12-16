"""Password and local JWT contracts, independent of user persistence details."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import timedelta

import jwt
import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone

from apps.accounts.auth_backends import (
    DjangoJWTBackend,
    get_auth_backend,
    jwt_signing_key,
)
from apps.accounts.models import User
from apps.accounts.repositories import UserRepository
from common.exceptions import AuthenticationError
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


@pytest.fixture
def user() -> User:
    return create_user(
        email="password-auth@example.com",
        password="correct-password",
        first_name="Local",
    )


def test_login_refresh_and_authenticated_profile(client: Client, user: User) -> None:
    response = client.post(
        "/api/v1/auth/login/",
        data={"email": user.email, "password": "correct-password"},
        content_type="application/json",
    )
    assert response.status_code == 200
    tokens = response.json()
    assert set(tokens) == {"access_token", "refresh_token"}
    access = jwt.decode(tokens["access_token"], jwt_signing_key(), algorithms=["HS256"])
    refresh = jwt.decode(
        tokens["refresh_token"], jwt_signing_key(), algorithms=["HS256"]
    )
    assert access["sub"] == refresh["sub"] == str(user.id)
    assert access["type"] == "access"
    assert access["email"] == user.email
    assert refresh["type"] == "refresh"
    assert "email" not in refresh
    assert access["exp"] - access["iat"] == 60 * (
        settings.JWT_ACCESS_TOKEN_LIFETIME_MINUTES
    )
    assert refresh["exp"] - refresh["iat"] == 86400 * (
        settings.JWT_REFRESH_TOKEN_LIFETIME_DAYS
    )

    response = client.post(
        "/api/v1/auth/refresh/",
        data={"refresh_token": tokens["refresh_token"]},
        content_type="application/json",
    )
    assert response.status_code == 200
    refreshed = response.json()
    assert set(refreshed) == set(tokens)
    backend = DjangoJWTBackend()
    assert backend.validate_access_token(refreshed["access_token"]) == user
    assert backend.refresh_tokens(refreshed["refresh_token"]).access_token

    response = client.get(
        "/api/v1/auth/me/",
        HTTP_AUTHORIZATION=f"Bearer {refreshed['access_token']}",
    )
    assert response.status_code == 200
    assert response.json() == {
        "id": user.id,
        "email": user.email,
        "first_name": "Local",
        "last_name": "",
        "is_instance_admin": False,
        "organizations": [],
    }


@pytest.mark.parametrize(
    ("case", "detail"),
    [
        ("unknown-email", "Invalid email or password"),
        ("wrong-password", "Invalid email or password"),
        ("unusable-password", "Invalid email or password"),
        ("disabled", "Account is disabled"),
        ("disabled-wrong-password", "Invalid email or password"),
    ],
)
def test_login_rejections(client: Client, user: User, case: str, detail: str) -> None:
    email, password = user.email, "correct-password"
    if case == "unknown-email":
        email = "unknown@example.com"
    if case in {"wrong-password", "disabled-wrong-password"}:
        password = "wrong-password"
    if case.startswith("disabled"):
        user.is_active = False
        user.save(update_fields=["is_active"])
    if case == "unusable-password":
        user.set_unusable_password()
        user.save(update_fields=["password"])

    response = client.post(
        "/api/v1/auth/login/",
        data={"email": email, "password": password},
        content_type="application/json",
    )
    assert response.status_code == 401
    assert response.json() == {"detail": detail, "code": "authentication_error"}


@pytest.mark.parametrize("token_type", ["access", "refresh"])
@pytest.mark.parametrize(
    ("case", "detail"),
    [
        ("expired", "{label} token has expired"),
        ("bad-signature", "Invalid {token_type} token"),
        ("raw-secret-key", "Invalid {token_type} token"),
        ("malformed", "Invalid {token_type} token"),
        ("wrong-type", "Invalid token type"),
        ("missing-subject", "Invalid token payload"),
        ("invalid-subject", "User not found"),
        ("deleted-user", "User not found"),
        ("disabled-user", "Account is disabled"),
    ],
)
def test_token_rejections(
    client: Client, user: User, token_type: str, case: str, detail: str
) -> None:
    payload = {
        "sub": str(user.id),
        "type": token_type,
        "exp": timezone.now() + timedelta(minutes=5),
    }
    secret = jwt_signing_key()
    if case == "expired":
        payload["exp"] = timezone.now() - timedelta(seconds=1)
    elif case == "bad-signature":
        secret = b"different-signing-secret-for-tests"
    elif case == "raw-secret-key":
        secret = settings.SECRET_KEY.encode()
    elif case == "wrong-type":
        payload["type"] = "refresh" if token_type == "access" else "access"
    elif case == "missing-subject":
        del payload["sub"]
    elif case == "invalid-subject":
        payload["sub"] = "not-an-integer"
    elif case == "deleted-user":
        user.delete()
    elif case == "disabled-user":
        user.is_active = False
        user.save(update_fields=["is_active"])
    token = "not-a-jwt" if case == "malformed" else jwt.encode(payload, secret)
    expected = detail.format(label=token_type.title(), token_type=token_type)

    backend = DjangoJWTBackend()
    validate = (
        backend.validate_access_token
        if token_type == "access"
        else backend.refresh_tokens
    )
    with pytest.raises(AuthenticationError) as error:
        validate(token)
    assert error.value.message == expected
    assert error.value.code == "authentication_error"

    if token_type == "access":
        response = client.get("/api/v1/auth/me/", HTTP_AUTHORIZATION=f"Bearer {token}")
    else:
        response = client.post(
            "/api/v1/auth/refresh/",
            data={"refresh_token": token},
            content_type="application/json",
        )
        assert response.json() == {
            "detail": expected,
            "code": "authentication_error",
        }
    assert response.status_code == 401


@pytest.mark.parametrize("token_type", ["access", "refresh"])
def test_a_password_change_ends_existing_sessions(user: User, token_type: str) -> None:
    """Stolen tokens die with the password, whichever tool changed it."""
    backend = DjangoJWTBackend()
    tokens = backend.generate_tokens(user)
    token = getattr(tokens, f"{token_type}_token")
    validate = (
        backend.validate_access_token
        if token_type == "access"
        else backend.refresh_tokens
    )
    validate(token)

    user.set_password("a-new-password")
    user.save(update_fields=["password"])

    with pytest.raises(AuthenticationError) as error:
        validate(token)
    assert error.value.message == "Session ended. Please sign in again."
    reloaded = UserRepository.get_by_id(user.id)
    assert reloaded is not None
    fresh = backend.generate_tokens(reloaded)
    assert backend.validate_access_token(fresh.access_token) == user


def test_token_lifetimes_follow_the_settings(settings, user: User) -> None:
    settings.JWT_ACCESS_TOKEN_LIFETIME_MINUTES = 5
    settings.JWT_REFRESH_TOKEN_LIFETIME_DAYS = 2

    tokens = DjangoJWTBackend().generate_tokens(user)

    key = jwt_signing_key()
    access = jwt.decode(tokens.access_token, key, algorithms=["HS256"])
    refresh = jwt.decode(tokens.refresh_token, key, algorithms=["HS256"])
    assert access["exp"] - access["iat"] == 5 * 60
    assert refresh["exp"] - refresh["iat"] == 2 * 86400


def test_the_signing_key_of_a_secret_key_never_changes(settings) -> None:
    """Changing the derivation would sign every user out on the next release."""
    settings.SECRET_KEY = "test-secret-key"

    assert jwt_signing_key() == bytes.fromhex(
        "34c903c40315bf761e4963f97b0bac7632d201c93b22c4093d6865ed5e5dabe8"
    )


def test_without_a_configured_backend_the_jwt_backend_is_used(settings) -> None:
    del settings.AUTH_BACKEND_CLASS
    get_auth_backend.cache_clear()
    try:
        assert type(get_auth_backend()) is DjangoJWTBackend
    finally:
        get_auth_backend.cache_clear()


class _ConfiguredBackend(DjangoJWTBackend):
    """A backend an operator names in AUTH_BACKEND_CLASS."""


def test_the_configured_backend_class_is_used(settings) -> None:
    settings.AUTH_BACKEND_CLASS = f"{__name__}.{_ConfiguredBackend.__name__}"
    get_auth_backend.cache_clear()
    try:
        assert type(get_auth_backend()) is _ConfiguredBackend
    finally:
        get_auth_backend.cache_clear()


@pytest.fixture
def server_time_zone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run the server five and a half hours east of UTC (POSIX TZ syntax)."""
    monkeypatch.setenv("TZ", "IST-05:30")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.usefixtures("server_time_zone")
def test_token_times_are_utc_whatever_the_server_time_zone(user: User) -> None:
    before = int(time.time())
    tokens = DjangoJWTBackend().generate_tokens(user)
    after = int(time.time())

    key = jwt_signing_key()
    for token in (tokens.access_token, tokens.refresh_token):
        claims = jwt.decode(token, key, algorithms=["HS256"])
        assert before <= claims["iat"] <= after
