"""Password and local JWT contracts, independent of user persistence details."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from datetime import timedelta
from unittest.mock import patch

import jwt
import pytest
from django.conf import settings
from django.test import Client
from django.utils import timezone

from apps.accounts import auth_backends
from apps.accounts.auth_backends import (
    SESSION_TOUCH_INTERVAL,
    DjangoJWTBackend,
    get_auth_backend,
    jwt_signing_key,
)
from apps.accounts.models import LoginSession, User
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
    session = LoginSession.objects.get(user=user)
    assert access["sid"] == refresh["sid"] == str(session.id)
    assert "pwd" not in access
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
    authentication = backend.validate_access_token(refreshed["access_token"])
    assert authentication.user == user
    assert authentication.session_id == session.id
    assert backend.refresh_tokens(refreshed["refresh_token"]).access_token
    # Refreshing keeps the device's one session.
    assert LoginSession.objects.filter(user=user).count() == 1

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
        "has_password": True,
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


_ENDED = "Session ended. Please sign in again."


def _revoke(session: LoginSession) -> None:
    LoginSession.objects.filter(id=session.id).update(revoked_at=timezone.now())


def _expire(session: LoginSession) -> None:
    LoginSession.objects.filter(id=session.id).update(expires_at=timezone.now())


def _foreign_session(payload: dict[str, object]) -> None:
    other = create_user("other@example.com", "other-password")
    DjangoJWTBackend().generate_tokens(other)
    payload["sid"] = str(LoginSession.objects.get(user=other).id)


def _disable(user: User) -> None:
    user.is_active = False
    user.save(update_fields=["is_active"])


#: How each rejected token differs from a valid one of the user's session.
_PAYLOAD_CHANGES = {
    "expired": lambda p: p.update(exp=timezone.now() - timedelta(seconds=1)),
    "missing-subject": lambda p: p.pop("sub"),
    "invalid-subject": lambda p: p.update(sub="not-an-integer"),
    "foreign-session": _foreign_session,
    "missing-session": lambda p: p.pop("sid"),
    "malformed-session": lambda p: p.update(sid="not-a-uuid"),
    "unknown-session": lambda p: p.update(sid=str(uuid.uuid4())),
}


def _raw_secret_key() -> bytes:
    return settings.SECRET_KEY.encode()


_SECRETS = {
    "bad-signature": lambda: b"different-signing-secret-for-tests",
    "raw-secret-key": _raw_secret_key,
}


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
        ("invalid-subject", _ENDED),
        ("foreign-session", _ENDED),
        ("missing-session", _ENDED),
        ("malformed-session", _ENDED),
        ("unknown-session", _ENDED),
        ("revoked-session", _ENDED),
        ("expired-session", _ENDED),
        ("deleted-user", _ENDED),
        ("disabled-user", "Account is disabled"),
    ],
)
def test_token_rejections(
    client: Client, user: User, token_type: str, case: str, detail: str
) -> None:
    backend = DjangoJWTBackend()
    backend.generate_tokens(user)
    session = LoginSession.objects.get(user=user)
    payload: dict[str, object] = {
        "sub": str(user.id),
        "sid": str(session.id),
        "type": token_type,
        "exp": timezone.now() + timedelta(minutes=5),
    }
    if case == "wrong-type":
        payload["type"] = "refresh" if token_type == "access" else "access"
    _PAYLOAD_CHANGES.get(case, lambda _p: None)(payload)
    {
        "revoked-session": lambda: _revoke(session),
        "expired-session": lambda: _expire(session),
        "deleted-user": user.delete,
        "disabled-user": lambda: _disable(user),
    }.get(case, lambda: None)()
    secret = _SECRETS.get(case, jwt_signing_key)()
    token = "not-a-jwt" if case == "malformed" else jwt.encode(payload, secret)
    expected = detail.format(label=token_type.title(), token_type=token_type)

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


def test_logins_open_separate_sessions_and_purge_expired_ones(user: User) -> None:
    backend = DjangoJWTBackend()
    first = backend.generate_tokens(user, "Mozilla/5.0 (X11; Linux x86_64) Firefox/1")
    second = backend.generate_tokens(user, "okhttp/4.12.0" + "x" * 1000)
    sessions = {s.user_agent: s for s in LoginSession.objects.filter(user=user)}
    assert len(sessions) == 2
    assert max(len(agent) for agent in sessions) == 512
    first_id = backend.validate_access_token(first.access_token).session_id
    second_id = backend.validate_access_token(second.access_token).session_id
    assert first_id != second_id

    LoginSession.objects.filter(id=first_id).update(expires_at=timezone.now())
    backend.generate_tokens(user)

    assert not LoginSession.objects.filter(id=first_id).exists()
    assert LoginSession.objects.filter(user=user).count() == 2
    # A client that does not name itself.
    assert LoginSession.objects.filter(user=user, user_agent="").count() == 1


def test_requests_record_use_at_most_every_few_minutes(user: User) -> None:
    backend = DjangoJWTBackend()
    tokens = backend.generate_tokens(user)
    session = LoginSession.objects.get(user=user)
    stale = timezone.now() - SESSION_TOUCH_INTERVAL - timedelta(seconds=1)
    LoginSession.objects.filter(id=session.id).update(last_used_at=stale)

    backend.validate_access_token(tokens.access_token)
    touched = LoginSession.objects.get(id=session.id).last_used_at
    assert touched > stale

    backend.validate_access_token(tokens.access_token)
    assert LoginSession.objects.get(id=session.id).last_used_at == touched

    due = touched + SESSION_TOUCH_INTERVAL
    with patch.object(auth_backends, "datetime") as clock:
        for now, recorded in (
            (due - timedelta(microseconds=1), touched),
            (due, due),
        ):
            clock.now.return_value = now
            backend.validate_access_token(tokens.access_token)
            stored = LoginSession.objects.get(id=session.id).last_used_at
            assert stored == recorded


def test_a_refresh_keeps_the_session_alive(settings, user: User) -> None:
    settings.JWT_REFRESH_TOKEN_LIFETIME_DAYS = 2
    backend = DjangoJWTBackend()
    tokens = backend.generate_tokens(user)
    session = LoginSession.objects.get(user=user)
    soon = timezone.now() + timedelta(hours=1)
    LoginSession.objects.filter(id=session.id).update(expires_at=soon)

    refreshed = backend.refresh_tokens(tokens.refresh_token)

    extended = LoginSession.objects.get(id=session.id).expires_at
    assert extended > timezone.now() + timedelta(days=1, hours=23)
    claims = jwt.decode(
        refreshed.refresh_token, jwt_signing_key(), algorithms=["HS256"]
    )
    assert claims["exp"] == int(extended.timestamp())


def test_a_clock_that_is_set_back_ends_no_session(user: User) -> None:
    """A server that started with a wrong time gets the right one from the network."""
    backend = DjangoJWTBackend()
    tokens = backend.generate_tokens(user)

    def from_the_future(token: str) -> str:
        claims = jwt.decode(token, jwt_signing_key(), algorithms=["HS256"])
        claims = {**claims, "iat": claims["iat"] + 7200, "exp": claims["exp"] + 7200}
        return jwt.encode(claims, jwt_signing_key(), algorithm="HS256")

    access = from_the_future(tokens.access_token)
    assert backend.validate_access_token(access).user == user
    refreshed = backend.refresh_tokens(from_the_future(tokens.refresh_token))
    assert backend.validate_access_token(refreshed.access_token).user == user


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
    assert error.value.message == _ENDED
    reloaded = UserRepository.get_by_id(user.id)
    assert reloaded is not None
    fresh = backend.generate_tokens(reloaded)
    assert backend.validate_access_token(fresh.access_token).user == user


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
