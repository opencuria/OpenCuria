"""Signing out: this device, one device, or every device of the user."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts import api as accounts_api
from apps.accounts.models import APIKey, LoginSession, User
from apps.accounts.repositories import LoginSessionRepository
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(accounts_api)

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
IPHONE_APP = "OpenCuria/42 CFNetwork/1568.100.1 Darwin/24.0.0"
#: Stable across test workers, which must collect the same test IDs.
UNKNOWN_SESSION = uuid.UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
def user() -> User:
    return create_user(email="devices@example.com", password="correct-password")


def sign_in(user: User, user_agent: str = FIREFOX) -> dict[str, str]:
    """Log in like a client of *user_agent* and return its bearer headers."""
    response = Client().post(
        "/api/v1/auth/login/",
        data={"email": user.email, "password": "correct-password"},
        content_type="application/json",
        headers={"User-Agent": user_agent},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def me(headers: dict[str, str]) -> int:
    """Whether the token still signs in: 200, or 401 once its session ended."""
    return Client().get("/api/v1/auth/sessions/", headers=headers).status_code


def test_users_see_the_devices_they_are_signed_in_on(user: User) -> None:
    browser = sign_in(user)
    sign_in(user, IPHONE_APP)
    other = create_user(email="other@example.com", password="correct-password")
    sign_in(other)
    LoginSession.objects.filter(user_agent=IPHONE_APP).update(
        last_used_at=timezone.now() + timedelta(seconds=5)
    )

    response = Client().get("/api/v1/auth/sessions/", headers=browser)

    assert response.status_code == 200
    sessions = response.json()
    assert [(s["device"], s["current"]) for s in sessions] == [
        ("OpenCuria app on iOS", False),
        ("Firefox on Linux", True),
    ]
    current = LoginSession.objects.get(user=user, user_agent=FIREFOX)
    assert sessions[1]["id"] == str(current.id)
    assert parse_datetime(sessions[1]["created_at"]) is not None
    assert parse_datetime(sessions[1]["last_used_at"]) is not None


def test_ended_and_expired_sessions_are_not_listed(user: User) -> None:
    browser = sign_in(user)
    sign_in(user, IPHONE_APP)
    sign_in(user, "curl/8.0")
    LoginSession.objects.filter(user_agent=IPHONE_APP).update(revoked_at=timezone.now())
    LoginSession.objects.filter(user_agent="curl/8.0").update(expires_at=timezone.now())

    response = Client().get("/api/v1/auth/sessions/", headers=browser)

    assert [s["device"] for s in response.json()] == ["Firefox on Linux"]


def test_logout_ends_this_device_only(user: User) -> None:
    browser = sign_in(user)
    phone = sign_in(user, IPHONE_APP)

    response = Client().post("/api/v1/auth/logout/", headers=browser)

    assert response.status_code == 204
    assert me(browser) == 401
    assert me(phone) == 200
    ended = LoginSession.objects.get(user=user, user_agent=FIREFOX)
    assert ended.revoked_at is not None
    # A second logout with the dead token is refused like every other request.
    assert Client().post("/api/v1/auth/logout/", headers=browser).status_code == 401


def test_logout_answers_when_the_session_ended_meanwhile(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another device ended the session between authentication and logout."""
    browser = sign_in(user)
    monkeypatch.setattr(
        LoginSessionRepository, "revoke", staticmethod(lambda *_args: [])
    )

    assert Client().post("/api/v1/auth/logout/", headers=browser).status_code == 204


def test_users_sign_out_one_other_device(user: User) -> None:
    browser = sign_in(user)
    phone = sign_in(user, IPHONE_APP)
    phone_session = LoginSession.objects.get(user=user, user_agent=IPHONE_APP)

    response = Client().delete(
        f"/api/v1/auth/sessions/{phone_session.id}/", headers=browser
    )

    assert response.status_code == 204
    assert me(phone) == 401
    assert me(browser) == 200
    again = Client().delete(
        f"/api/v1/auth/sessions/{phone_session.id}/", headers=browser
    )
    assert again.status_code == 404


def test_users_cannot_end_sessions_of_others(user: User) -> None:
    browser = sign_in(user)
    other = create_user(email="victim@example.com", password="correct-password")
    victim = sign_in(other)
    victim_session = LoginSession.objects.get(user=other)

    for session_id in (victim_session.id, uuid.uuid4()):
        response = Client().delete(
            f"/api/v1/auth/sessions/{session_id}/", headers=browser
        )
        assert response.status_code == 404
        assert response.json()["code"] == "not_found"
    assert me(victim) == 200


def test_signing_out_everywhere_ends_every_session_of_the_user(user: User) -> None:
    browser = sign_in(user)
    phone = sign_in(user, IPHONE_APP)
    other = create_user(email="bystander@example.com", password="correct-password")
    bystander = sign_in(other)

    response = Client().delete("/api/v1/auth/sessions/", headers=browser)

    assert response.status_code == 204
    assert (me(browser), me(phone), me(bystander)) == (401, 401, 200)
    assert not LoginSession.objects.filter(user=user, revoked_at__isnull=True).exists()


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/auth/logout/"),
        ("get", "/api/v1/auth/sessions/"),
        ("delete", "/api/v1/auth/sessions/"),
        ("delete", f"/api/v1/auth/sessions/{UNKNOWN_SESSION}/"),
    ],
)
def test_api_keys_never_manage_sign_ins(user: User, method: str, path: str) -> None:
    sign_in(user)
    token = f"kai_{generate_api_token()}"
    APIKey.objects.create(
        user=user,
        name="Automation",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        permissions=[],
    )

    response = getattr(Client(), method)(path, headers={"X-API-Key": token})

    assert response.status_code == 401
    assert LoginSession.objects.filter(user=user, revoked_at__isnull=True).exists()
