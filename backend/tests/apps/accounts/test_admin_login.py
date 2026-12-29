"""Django's admin counts failed logins together with the web app."""

from __future__ import annotations

import pytest
from django.test import Client

from apps.accounts.admin_login import AdminLoginBackend
from apps.accounts.auth_backends import FailedLogins
from apps.accounts.models import User
from common.exceptions import TooManyAttemptsError
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db

PASSWORD = "correct-password"


@pytest.fixture
def user() -> User:
    return create_user(email="limits@example.com", password=PASSWORD)


def _admin_login(client: Client, password: str) -> bool:
    """Sign in to Django's admin; whether it worked."""
    credentials = {"username": "limits@example.com", "password": password}
    client.post("/admin/login/", credentials)
    return "_auth_user_id" in client.session


def test_the_admin_locks_an_email_like_the_web_app(client: Client, user: User) -> None:
    """Guesses at one login count for the other: it is the same password."""
    user.is_staff = True
    user.save(update_fields=["is_staff"])
    for _ in range(FailedLogins.LIMIT - 1):
        assert not _admin_login(client, "wrong")
    assert _admin_login(client, PASSWORD)
    client.logout()

    # The successful login started a new count.
    for _ in range(FailedLogins.LIMIT):
        assert not _admin_login(client, "wrong")

    assert not _admin_login(client, PASSWORD)
    with pytest.raises(TooManyAttemptsError):
        FailedLogins().require_allowed(user.email)


@pytest.mark.parametrize(
    "credentials", [{}, {"username": "limits@example.com"}, {"password": PASSWORD}]
)
def test_the_admin_needs_an_email_and_a_password(
    user: User, credentials: dict[str, str]
) -> None:
    assert AdminLoginBackend().authenticate(None, **credentials) is None
    FailedLogins().require_allowed(user.email)
