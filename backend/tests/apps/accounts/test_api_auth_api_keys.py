"""API key authentication contract for REST requests."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.test import Client, RequestFactory
from django.utils import timezone

from apps.accounts.api_auth import (
    API_KEY_ATTRIBUTE,
    APIKeyBearer,
    APIKeyInHeader,
)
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


@pytest.mark.parametrize("scheme", [APIKeyBearer(), APIKeyInHeader()])
def test_both_schemes_attach_the_key_and_its_user_to_the_request(
    user: User, scheme: APIKeyBearer | APIKeyInHeader
):
    key, token = _issue_key(user)
    request = RequestFactory().get(PROFILE_URL)

    assert scheme.authenticate(request, token) == user

    assert request.user == user
    assert getattr(request, API_KEY_ATTRIBUTE) == key


def test_the_bearer_scheme_leaves_jwt_tokens_to_jwt_auth(
    user: User, django_assert_num_queries
):
    """A JWT never costs an API key lookup on its way to the JWT scheme."""
    _issue_key(user)
    request = RequestFactory().get(PROFILE_URL)

    with django_assert_num_queries(0):
        assert APIKeyBearer().authenticate(request, "eyJhbGciOi.e30.sig") is None

    assert not hasattr(request, API_KEY_ATTRIBUTE)


@pytest.mark.parametrize("key", ["", None], ids=["empty", "missing"])
def test_the_header_scheme_needs_a_key(key: str | None, django_assert_num_queries):
    request = RequestFactory().get(PROFILE_URL)

    with django_assert_num_queries(0):
        assert APIKeyInHeader().authenticate(request, key) is None

    assert not hasattr(request, API_KEY_ATTRIBUTE)
