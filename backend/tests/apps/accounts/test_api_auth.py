"""The account behind an authenticated REST request."""

from __future__ import annotations

import uuid

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from ninja.errors import AuthenticationError

from apps.accounts.api_auth import (
    API_KEY_ATTRIBUTE,
    LOGIN_SESSION_ATTRIBUTE,
    JWTAuth,
    authenticated_user,
    check_api_key_permission,
    entry_grant,
    login_session_id,
)
from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import APIKey, APIKeyPermission, LoginSession
from common.tickets import EntryGrant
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


def test_a_token_signs_the_request_in_as_its_user_and_session(
    rf: RequestFactory,
) -> None:
    user = create_user("signed-in@example.com")
    token = DjangoJWTBackend().generate_tokens(user).access_token
    request = rf.get("/")

    assert JWTAuth().authenticate(request, token) == user
    assert request.user == user
    assert login_session_id(request) == LoginSession.objects.get(user=user).id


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


def test_entry_grants_name_the_login_session_or_api_key(rf: RequestFactory) -> None:
    user = create_user("grants@example.com")
    session_id = uuid.uuid4()
    jwt_request = rf.get("/")
    jwt_request.user = user
    setattr(jwt_request, LOGIN_SESSION_ATTRIBUTE, session_id)
    key_request = rf.get("/")
    key_request.user = user
    key = APIKey.objects.create(user=user, name="k", key_hash="h", key_prefix="kai_")
    setattr(key_request, API_KEY_ATTRIBUTE, key)

    assert login_session_id(jwt_request) == session_id
    assert entry_grant(jwt_request) == EntryGrant(user.id, f"s:{session_id}")
    assert login_session_id(key_request) is None
    assert entry_grant(key_request) == EntryGrant(user.id, f"k:{key.id}")


def test_entry_grants_need_a_session_or_key(rf: RequestFactory) -> None:
    request = rf.get("/")
    request.user = create_user("no-grant@example.com")
    setattr(request, LOGIN_SESSION_ATTRIBUTE, "not-a-uuid")

    with pytest.raises(AuthenticationError):
        entry_grant(request)
