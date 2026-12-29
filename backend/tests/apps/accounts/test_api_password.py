"""Changing one's password signs out every device, this one gets a new session."""

from __future__ import annotations

import pytest
from django.core.cache import cache
from django.test import Client

from apps.accounts import api as accounts_api
from apps.accounts.auth_backends import FailedLogins
from apps.accounts.models import APIKey, LoginSession, User
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(accounts_api)

PASSWORD_URL = "/api/v1/auth/password/"
OLD_PASSWORD = "old-password-value"
NEW_PASSWORD = "a-much-better-passphrase-42"


@pytest.fixture(autouse=True)
def _forget_attempts():
    """Failed logins and rate limits live in the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def user() -> User:
    return create_user(
        email="password-change@example.com",
        password="old-password-value",
        first_name="Pat",
    )


def sign_in(user: User, password: str = OLD_PASSWORD) -> dict[str, str]:
    response = Client().post(
        "/api/v1/auth/login/",
        data={"email": user.email, "password": password},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def change(headers: dict[str, str], current: str, new: str = NEW_PASSWORD):
    return Client().post(
        PASSWORD_URL,
        data={"current_password": current, "new_password": new},
        content_type="application/json",
        headers=headers,
    )


def me(headers: dict[str, str]) -> int:
    """Whether the token still signs in: 200, or 401 once its session ended."""
    return Client().get("/api/v1/auth/sessions/", headers=headers).status_code


def test_a_new_password_signs_out_every_device_but_keeps_this_one(user: User) -> None:
    browser = sign_in(user)
    phone = sign_in(user)

    response = change(browser, "old-password-value")

    assert response.status_code == 200
    tokens = response.json()
    fresh = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert (me(browser), me(phone), me(fresh)) == (401, 401, 200)
    refreshed = Client().post(
        "/api/v1/auth/refresh/",
        data={"refresh_token": tokens["refresh_token"]},
        content_type="application/json",
    )
    assert refreshed.status_code == 200
    user.refresh_from_db()
    assert user.check_password(NEW_PASSWORD)
    assert LoginSession.objects.filter(user=user, revoked_at__isnull=True).count() == 1
    assert sign_in(user, NEW_PASSWORD)


def test_a_wrong_current_password_changes_nothing_and_counts_as_failed_login(
    user: User,
) -> None:
    browser = sign_in(user)

    response = change(browser, "not-my-password")

    assert response.status_code == 400
    assert response.json() == {
        "detail": "The current password is wrong.",
        "code": "wrong_password",
    }
    assert me(browser) == 200
    user.refresh_from_db()
    assert user.check_password("old-password-value")
    assert cache.get(FailedLogins._key(user.email)) == 1


def test_a_locked_account_cannot_change_its_password(user: User) -> None:
    browser = sign_in(user)
    for _ in range(FailedLogins.LIMIT):
        FailedLogins().record_failure(user.email)

    response = change(browser, "old-password-value")

    assert response.status_code == 429
    assert response.json()["code"] == "too_many_attempts"


@pytest.mark.parametrize(
    ("new", "message"),
    [
        ("short", "This password is too short."),
        ("password-change", "too similar"),
        ("12345678901234", "entirely numeric"),
        ("password123", "too common"),
    ],
)
def test_new_passwords_follow_the_password_rules(
    user: User, new: str, message: str
) -> None:
    browser = sign_in(user)

    response = change(browser, "old-password-value", new)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    assert message in response.json()["detail"]
    assert me(browser) == 200
    user.refresh_from_db()
    assert user.check_password("old-password-value")


def test_sso_accounts_have_no_password_to_change() -> None:
    from apps.accounts.auth_backends import DjangoJWTBackend

    sso_user = create_user(email="sso-only@example.com")
    token = DjangoJWTBackend().generate_tokens(sso_user).access_token
    headers = {"Authorization": f"Bearer {token}"}

    response = change(headers, "", NEW_PASSWORD)

    assert response.status_code == 409
    assert response.json()["code"] == "password_unavailable"
    assert cache.get(FailedLogins._key(sso_user.email)) is None
    sso_user.refresh_from_db()
    assert not sso_user.has_usable_password()


def test_password_changes_are_rate_limited_per_account(user: User) -> None:
    browser = sign_in(user)
    answers = [change(browser, "wrong").status_code for _ in range(6)]

    assert answers[:5] == [400] * 5
    assert answers[5] == 429


def test_api_keys_cannot_change_passwords(user: User) -> None:
    token = f"kai_{generate_api_token()}"
    APIKey.objects.create(
        user=user,
        name="Automation",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[],
    )

    response = change({"X-API-Key": token}, "old-password-value")

    assert response.status_code == 401
    user.refresh_from_db()
    assert user.check_password("old-password-value")
