"""API key authentication contract for REST requests."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.models import APIKey, APIKeyPermission, User
from common.utils import generate_api_token, hash_token
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db

PROFILE_URL = "/api/v1/auth/me/"


@pytest.fixture
def user() -> User:
    return create_user(email="api-key-auth@example.com")


def _issue_key(user: User, **fields) -> tuple[APIKey, str]:
    token = f"kai_{generate_api_token()}"
    fields.setdefault(
        "permissions",
        [APIKeyPermission.ORGANIZATIONS_READ.value],
    )
    key = APIKey.objects.create(
        user=user,
        name="Integration",
        key_hash=hash_token(token),
        key_prefix=token[:12],
        **fields,
    )
    return key, token


@pytest.mark.parametrize("header", ["Authorization", "X-API-Key"])
def test_rest_accepts_active_key_and_records_last_use(user: User, header: str):
    key, token = _issue_key(user, expires_at=timezone.now() + timedelta(days=1))
    value = f"Bearer {token}" if header == "Authorization" else token

    response = Client().get(PROFILE_URL, headers={header: value})

    assert response.status_code == 200
    key.refresh_from_db()
    assert key.last_used_at is not None


@pytest.mark.parametrize(
    "fields",
    [
        {"is_active": False},
        {"expires_at": timezone.now() - timedelta(minutes=1)},
    ],
    ids=["revoked", "expired"],
)
def test_rest_rejects_unusable_key_without_recording_use(
    user: User, fields: dict[str, object]
):
    key, token = _issue_key(user, **fields)

    response = Client().get(PROFILE_URL, HTTP_X_API_KEY=token)

    assert response.status_code == 401
    key.refresh_from_db()
    assert key.last_used_at is None


def test_rest_rejects_unknown_key():
    response = Client().get(PROFILE_URL, HTTP_X_API_KEY="kai_unknown")

    assert response.status_code == 401


@pytest.mark.parametrize("header", ["Authorization", "X-API-Key"])
def test_rest_rejects_key_of_deactivated_user(user: User, header: str):
    """Deactivating a user offboards them, including every key they created."""
    key, token = _issue_key(user)
    User.objects.filter(pk=user.pk).update(is_active=False)
    value = f"Bearer {token}" if header == "Authorization" else token

    response = Client().get(PROFILE_URL, headers={header: value})

    assert response.status_code == 401
    key.refresh_from_db()
    assert key.is_active is True
    assert key.last_used_at is None

    User.objects.filter(pk=user.pk).update(is_active=True)
    assert Client().get(PROFILE_URL, headers={header: value}).status_code == 200
