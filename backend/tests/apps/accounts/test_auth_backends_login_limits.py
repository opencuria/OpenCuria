"""Credential endpoints are throttled per client and failed logins per email."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from django.test import Client, RequestFactory
from ninja.conf import settings as ninja_settings

from apps.accounts import auth_backends
from apps.accounts.api_auth import CredentialRateThrottle
from apps.accounts.auth_backends import FailedLogins
from apps.accounts.models import User
from common.exceptions import TooManyAttemptsError
from tests.apps.accounts.factories import create_user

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


def test_guessed_passwords_leave_the_budget_of_other_endpoints_alone(
    rf: RequestFactory,
) -> None:
    """Devices behind the same address must still renew their tokens."""
    login, refresh = CredentialRateThrottle("login"), CredentialRateThrottle("refresh")
    request = rf.get("/")

    assert [login.allow_request(request) for _ in range(11)] == [True] * 10 + [False]
    assert refresh.allow_request(request)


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


class RecordingCache:
    """A cache that records the calls of FailedLogins; *expire_before_incr*
    makes a counter vanish between its add and its increment, as when its
    window ends just then."""

    def __init__(self, *, expire_before_incr: bool = False) -> None:
        self.values: dict[str, int] = {}
        self.calls: list[tuple[object, ...]] = []
        self.expire_before_incr = expire_before_incr

    def get(self, key: str, default: int = 0) -> int:
        return self.values.get(key, default)

    def add(self, key: str, value: int, timeout: int) -> bool:
        self.calls.append(("add", key, value, timeout))
        if key in self.values:
            return False
        self.values[key] = value
        return True

    def incr(self, key: str) -> int:
        self.calls.append(("incr", key))
        if self.expire_before_incr:
            self.expire_before_incr = False
            del self.values[key]
        if key not in self.values:
            raise ValueError(key)
        self.values[key] += 1
        return self.values[key]

    def set(self, key: str, value: int, timeout: int) -> None:
        self.calls.append(("set", key, value, timeout))
        self.values[key] = value


def test_a_failure_window_starts_atomically_with_the_first_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """add() opens the window once; increments never move its end."""
    cache = RecordingCache()
    monkeypatch.setattr(auth_backends, "cache", cache)
    failed = FailedLogins()
    key = FailedLogins._key("Ada@Example.com")

    failed.record_failure("Ada@Example.com")
    failed.record_failure("ada@example.com ")

    window = FailedLogins.WINDOW_SECONDS
    assert window == 15 * 60
    assert cache.calls == [("add", key, 0, window), ("incr", key)] * 2
    assert cache.values == {key: 2}


def test_a_counter_that_expired_before_its_increment_starts_a_new_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = RecordingCache(expire_before_incr=True)
    monkeypatch.setattr(auth_backends, "cache", cache)
    key = FailedLogins._key("ada@example.com")

    FailedLogins().record_failure("ada@example.com")

    assert cache.calls[-1] == ("set", key, 1, FailedLogins.WINDOW_SECONDS)
    assert cache.values == {key: 1}


def test_an_email_without_failures_is_never_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(FailedLogins, "LIMIT", 1)

    FailedLogins().require_allowed("fresh@example.com")


def test_failures_count_per_lower_cased_email() -> None:
    """Emails differ unless they differ only in case: ß is not SS."""
    failed = FailedLogins()
    for _ in range(FailedLogins.LIMIT):
        failed.record_failure("straße@example.com")

    with pytest.raises(TooManyAttemptsError):
        failed.require_allowed("STRAßE@example.com")
    failed.require_allowed("strasse@example.com")
