"""Credential endpoints are throttled per client and failed logins per email."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import Client
from ninja.conf import settings as ninja_settings

from apps.accounts.auth_backends import FailedLogins
from apps.accounts.models import User
from apps.accounts.tests.factories import create_user

pytestmark = pytest.mark.django_db

PASSWORD = "correct-password"


@pytest.fixture
def user() -> User:
    return create_user(email="limits@example.com", password=PASSWORD)


def _login(client: Client, email: str, password: str, **headers: str):
    return client.post(
        "/api/v1/auth/login/",
        data={"email": email, "password": password},
        content_type="application/json",
        headers=headers,
    )


def test_login_is_throttled_per_client_address(client: Client) -> None:
    statuses = [
        _login(client, f"guess-{index}@example.com", "wrong").status_code
        for index in range(11)
    ]

    assert statuses == [401] * 10 + [429]


def test_bundled_proxy_address_is_used_not_the_client_supplied_list(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With one trusted proxy, spoofed X-Forwarded-For prefixes share one budget."""
    monkeypatch.setattr(ninja_settings, "NUM_PROXIES", 1)

    statuses = [
        _login(
            client,
            f"guess-{index}@example.com",
            "wrong",
            x_forwarded_for=f"198.51.100.{index}, 203.0.113.7",
        ).status_code
        for index in range(11)
    ]

    assert statuses == [401] * 10 + [429]


@pytest.mark.parametrize(
    ("path", "payload"),
    [
        ("/api/v1/auth/refresh/", {"refresh_token": "invalid"}),
        (
            "/api/v1/auth/sso/callback/",
            {"code": "abc", "redirect_uri": "https://cp.example.com/sso/callback"},
        ),
    ],
)
def test_token_endpoints_are_throttled(
    client: Client, path: str, payload: dict[str, str]
) -> None:
    statuses = [
        client.post(path, data=payload, content_type="application/json").status_code
        for _ in range(11)
    ]

    assert 429 not in statuses[:10]
    assert statuses[10] == 429


def test_failed_logins_lock_the_email_across_addresses(
    client: Client, user: User
) -> None:
    statuses = [
        _login(
            client, user.email, "wrong", x_forwarded_for=f"198.51.100.{index}"
        ).status_code
        for index in range(FailedLogins.LIMIT + 1)
    ]

    assert statuses == [401] * FailedLogins.LIMIT + [429]
    locked = _login(client, user.email.upper(), PASSWORD, x_forwarded_for="1.2.3.4")
    assert locked.status_code == 429
    assert locked.json()["code"] == "too_many_attempts"
    other = create_user(email="other@example.com", password=PASSWORD)
    assert _login(client, other.email, PASSWORD).status_code == 200


def test_successful_login_resets_the_failure_count(client: Client, user: User) -> None:
    for index in range(FailedLogins.LIMIT - 1):
        _login(client, user.email, "wrong", x_forwarded_for=f"198.51.100.{index}")
    success = _login(client, user.email, PASSWORD, x_forwarded_for="1.1.1.1")
    assert success.status_code == 200

    statuses = [
        _login(
            client, user.email, "wrong", x_forwarded_for=f"203.0.113.{index}"
        ).status_code
        for index in range(FailedLogins.LIMIT)
    ]

    assert statuses == [401] * FailedLogins.LIMIT


def test_unknown_email_spends_one_password_hash(client: Client) -> None:
    with patch("apps.accounts.repositories.make_password") as make_password:
        response = _login(client, "nobody@example.com", "guess")

    assert response.status_code == 401
    make_password.assert_called_once_with("guess")
