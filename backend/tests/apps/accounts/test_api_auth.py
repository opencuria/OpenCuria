"""The account behind an authenticated REST request."""

from __future__ import annotations

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from ninja.errors import AuthenticationError

from apps.accounts.api_auth import (
    API_KEY_ATTRIBUTE,
    authenticated_user,
    check_api_key_permission,
)
from apps.accounts.models import APIKey, APIKeyPermission
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db


def test_authenticated_user_returns_the_account_of_the_request(
    rf: RequestFactory,
) -> None:
    request = rf.get("/")
    request.user = create_user("member@example.com")

    assert authenticated_user(request) == request.user


def test_authenticated_user_answers_401_without_an_account(rf: RequestFactory) -> None:
    request = rf.get("/")
    request.user = AnonymousUser()

    with pytest.raises(AuthenticationError) as error:
        authenticated_user(request)

    assert error.value.status_code == 401


def test_jwt_requests_pass_every_api_key_permission_check(rf: RequestFactory) -> None:
    """Permissions narrow API keys only; a JWT request carries no key."""
    request = rf.get("/")

    assert check_api_key_permission(request, APIKeyPermission.WORKSPACES_CREATE)
    assert check_api_key_permission(request, "unknown:permission")


def test_api_key_requests_pass_only_the_key_s_permissions(rf: RequestFactory) -> None:
    request = rf.get("/")
    key = APIKey(permissions=[APIKeyPermission.WORKSPACES_READ.value])
    setattr(request, API_KEY_ATTRIBUTE, key)

    assert check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ)
    assert not check_api_key_permission(request, APIKeyPermission.WORKSPACES_CREATE)
