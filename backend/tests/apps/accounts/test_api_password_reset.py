"""Forgotten passwords: a mailed link sets a new one, if the instance sends email."""

from __future__ import annotations

import pytest
from django.core import mail as django_mail
from django.core.cache import cache
from django.test import Client
from pytest_django.fixtures import Settings

from apps.accounts import api as accounts_api
from apps.accounts.auth_backends import FailedLogins
from apps.accounts.models import User
from apps.accounts.services.password_reset import (
    EMAIL_LINK_LIFETIME,
    PasswordResetService,
)
from tests.apps.accounts.factories import create_user
from tests.support.mail import enable_email, send_inline
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(accounts_api)

NEW_PASSWORD = "a-much-better-passphrase-42"


@pytest.fixture(autouse=True)
def _forget_attempts():
    """Failed logins and rate limits live in the cache."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def user() -> User:
    return create_user(email="forgot@example.com", password="old-password-value")


def post(path: str, body: dict[str, str]):
    return Client().post(
        f"/api/v1/auth/{path}", data=body, content_type="application/json"
    )


def token_for(user: User) -> str:
    url = PasswordResetService().link(user, EMAIL_LINK_LIFETIME).url
    return url.rsplit("/reset-password/", 1)[1]


def test_providers_tell_whether_the_instance_sends_email(settings: Settings) -> None:
    settings.SMTP_HOST = ""
    assert Client().get("/api/v1/auth/providers/").json()["email_enabled"] is False

    enable_email(settings)
    assert Client().get("/api/v1/auth/providers/").json()["email_enabled"] is True


def test_forgot_password_answers_alike_for_known_and_unknown_addresses(
    user: User,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    mailoutbox: list[django_mail.EmailMessage],
) -> None:
    enable_email(settings)
    send_inline(monkeypatch)

    known = post("password/forgot/", {"email": user.email})
    unknown = post("password/forgot/", {"email": "nobody@example.com"})

    assert (known.status_code, unknown.status_code) == (204, 204)
    assert [m.to for m in mailoutbox] == [[user.email]]


def test_forgot_password_is_unavailable_without_email(
    user: User, settings: Settings
) -> None:
    settings.SMTP_HOST = ""

    response = post("password/forgot/", {"email": user.email})

    assert response.status_code == 409
    assert response.json()["code"] == "email_not_sent"


def test_forgot_password_is_rate_limited(user: User, settings: Settings) -> None:
    settings.SMTP_HOST = ""

    codes = [
        post("password/forgot/", {"email": user.email}).status_code for _ in range(11)
    ]

    assert codes[-1] == 429


def test_a_link_is_checked_then_sets_a_password_that_signs_in(user: User) -> None:
    token = token_for(user)
    for _ in range(FailedLogins.LIMIT):
        FailedLogins().record_failure(user.email)

    checked = post("password/reset/check/", {"token": token})
    reset = post("password/reset/", {"token": token, "new_password": NEW_PASSWORD})

    assert (checked.status_code, checked.json()) == (200, {"email": user.email})
    assert (reset.status_code, reset.json()) == (200, {"email": user.email})
    login = post("login/", {"email": user.email, "password": NEW_PASSWORD})
    assert login.status_code == 200
    again = post("password/reset/", {"token": token, "new_password": "other-pass-77"})
    assert (again.status_code, again.json()["code"]) == (400, "link_invalid")


def test_invalid_links_and_weak_passwords_are_refused(user: User) -> None:
    checked = post("password/reset/check/", {"token": "forged"})
    weak = post("password/reset/", {"token": token_for(user), "new_password": "abc"})

    assert (checked.status_code, checked.json()["code"]) == (400, "link_invalid")
    assert (weak.status_code, weak.json()["code"]) == (400, "invalid_request")
    user.refresh_from_db()
    assert user.check_password("old-password-value")


def test_links_of_accounts_that_lost_their_password_conflict(user: User) -> None:
    """A link issued before the account switched to SSO only."""
    token = token_for(user)
    original_user_of = PasswordResetService.user_of

    def without_password(self: PasswordResetService, value: str) -> User:
        found = original_user_of(self, value)
        found.set_unusable_password()
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(PasswordResetService, "user_of", without_password)
        response = post(
            "password/reset/", {"token": token, "new_password": NEW_PASSWORD}
        )

    assert (response.status_code, response.json()["code"]) == (
        409,
        "password_unavailable",
    )
