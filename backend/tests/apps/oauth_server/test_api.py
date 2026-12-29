"""The web app's consent and connected-apps endpoints (JWT sessions only)."""

from __future__ import annotations

import uuid

import pytest
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import User
from apps.accounts.services.api_keys import APIKeyService
from apps.oauth_server import api as oauth_api
from apps.oauth_server.models import AuthorizationCode, OAuthGrant
from apps.oauth_server.services.authorization import AuthorizationService
from apps.oauth_server.services.tokens import TokenService
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.conftest import PUBLIC_URL
from tests.apps.oauth_server.factories import (
    approved_code,
    authorize_params,
    document_client,
    pkce,
    query_of,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(oauth_api)

LOOPBACK = "http://localhost:4000/callback"


@pytest.fixture
def user() -> User:
    return create_user("webapp@example.com")


def _signed_in(user: User) -> dict[str, str]:
    tokens = DjangoJWTBackend().generate_tokens(user, "Firefox")
    return {"Authorization": f"Bearer {tokens.access_token}"}


def _with_api_key(user: User) -> dict[str, str]:
    _key, raw = APIKeyService().create_key(
        user=user, name="script", expires_at=None, permissions=None
    )
    return {"Authorization": f"Bearer {raw}"}


def _pending_request() -> str:
    url = AuthorizationService().start(
        authorize_params(document_client(), LOOPBACK, pkce().challenge)
    )
    return query_of(url)["request"]


def test_the_consent_page_shows_the_request_and_records_the_decision(user) -> None:
    request_id = _pending_request()
    headers = _signed_in(user)
    http = Client()

    shown = http.get(f"/api/v1/oauth/requests/{request_id}/", headers=headers)
    decided = http.post(
        f"/api/v1/oauth/requests/{request_id}/decision/",
        data={"approve": True},
        content_type="application/json",
        headers=headers,
    )
    again = http.post(
        f"/api/v1/oauth/requests/{request_id}/decision/",
        data={"approve": True},
        content_type="application/json",
        headers=headers,
    )

    assert shown.status_code == 200
    body = shown.json()
    assert (body["client_name"], body["client_host"]) == ("Claude Code", "claude.ai")
    assert body["redirect_host"] == "localhost"
    assert body["loopback_only"] is True
    assert decided.status_code == 200
    assert decided.json()["redirect_url"].startswith(f"{LOOPBACK}?code=")
    assert AuthorizationCode.objects.get().user == user
    assert again.status_code == 404
    assert again.json()["code"] == "not_found"


def test_a_denial_returns_access_denied(user) -> None:
    request_id = _pending_request()

    decided = Client().post(
        f"/api/v1/oauth/requests/{request_id}/decision/",
        data={"approve": False},
        content_type="application/json",
        headers=_signed_in(user),
    )

    assert query_of(decided.json()["redirect_url"])["error"] == "access_denied"


def test_unknown_requests_are_404_and_api_keys_cannot_approve(user) -> None:
    http = Client()
    unknown = http.get(
        f"/api/v1/oauth/requests/{uuid.uuid4()}/", headers=_signed_in(user)
    )
    request_id = _pending_request()
    by_key = http.post(
        f"/api/v1/oauth/requests/{request_id}/decision/",
        data={"approve": True},
        content_type="application/json",
        headers=_with_api_key(user),
    )
    anonymous = http.get(f"/api/v1/oauth/requests/{request_id}/")

    assert unknown.status_code == 404
    assert "expired" in unknown.json()["detail"]
    assert by_key.status_code == anonymous.status_code == 401
    assert not AuthorizationCode.objects.exists()


def test_connected_apps_lists_the_mcp_url_and_disconnects(user) -> None:
    oauth_client = document_client()
    code, pair = approved_code(user, oauth_client)
    token = (
        TokenService()
        .exchange_code(
            {
                "client_id": oauth_client.client_id,
                "code": code,
                "code_verifier": pair.verifier,
            }
        )
        .access_token
    )
    grant = OAuthGrant.objects.get()
    headers = _signed_in(user)
    http = Client()

    listed = http.get("/api/v1/auth/connected-apps/", headers=headers)
    removed = http.delete(f"/api/v1/auth/connected-apps/{grant.id}/", headers=headers)
    again = http.delete(f"/api/v1/auth/connected-apps/{grant.id}/", headers=headers)
    by_key = http.get("/api/v1/auth/connected-apps/", headers=_with_api_key(user))

    assert listed.status_code == 200
    assert listed.json()["mcp_url"] == f"{PUBLIC_URL}/api/v1/mcp"
    [app] = listed.json()["apps"]
    assert (app["id"], app["name"], app["host"]) == (
        str(grant.id),
        "Claude Code",
        "claude.ai",
    )
    assert removed.status_code == 204
    assert TokenService().authenticate(token) is None
    assert again.status_code == 404
    assert by_key.status_code == 401
