"""The OAuth protocol endpoints over HTTP, as Claude and Claude Code call them."""

from __future__ import annotations

import base64
import json
from urllib.parse import urlencode

import pytest
from django.test import Client

from apps.oauth_server import views
from apps.oauth_server.models import OAuthClient
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.conftest import PUBLIC_URL
from tests.apps.oauth_server.factories import (
    CLAUDE_CALLBACK,
    approved_code,
    authorize_params,
    document_client,
    pkce,
)
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db

FORM = "application/x-www-form-urlencoded"


def _token(client: Client, data: dict[str, str], **headers: str):
    return client.post(
        "/api/v1/oauth/token", data=urlencode(data), content_type=FORM, headers=headers
    )


@pytest.mark.parametrize(
    "path",
    [
        "/.well-known/oauth-protected-resource",
        "/.well-known/oauth-protected-resource/api/v1/mcp",
        "/.well-known/oauth-authorization-server",
    ],
)
def test_discovery_documents_are_public_json(path: str) -> None:
    response = Client().get(path)

    assert response.status_code == 200
    assert response["Cache-Control"] == "public, max-age=300"
    body = response.json()
    assert PUBLIC_URL in json.dumps(body)
    assert Client().post(path).status_code == 405


def test_authorize_sends_the_browser_to_the_consent_page() -> None:
    client = document_client()

    response = Client().get(
        "/api/v1/oauth/authorize",
        authorize_params(client, "http://localhost:4000/callback", pkce().challenge),
    )

    assert response.status_code == 302
    assert response["Location"].startswith(f"{PUBLIC_URL}/oauth/authorize?request=")
    assert Client().post("/api/v1/oauth/authorize").status_code == 405


def test_the_token_endpoint_exchanges_codes_and_refreshes() -> None:
    user = create_user("views@example.com")
    oauth_client = document_client()
    code, pair = approved_code(user, oauth_client)
    http = Client()

    issued = _token(
        http,
        {
            "grant_type": "authorization_code",
            "client_id": oauth_client.client_id,
            "code": code,
            "code_verifier": pair.verifier,
            "redirect_uri": "http://localhost:4242/callback",
        },
    )
    refreshed = _token(
        http,
        {
            "grant_type": "refresh_token",
            "client_id": oauth_client.client_id,
            "refresh_token": issued.json()["refresh_token"],
        },
    )
    replayed = _token(
        http,
        {
            "grant_type": "refresh_token",
            "client_id": oauth_client.client_id,
            "refresh_token": issued.json()["refresh_token"],
        },
    )

    assert issued.status_code == 200
    assert issued["Cache-Control"] == "no-store"
    assert issued.json()["token_type"] == "Bearer"
    assert refreshed.status_code == 200
    assert replayed.status_code == 400
    assert replayed.json()["error"] == "invalid_grant"


@pytest.mark.parametrize(
    ("body", "content_type", "headers", "status", "error"),
    [
        ({"grant_type": "password"}, FORM, {}, 400, "unsupported_grant_type"),
        (
            {"grant_type": "authorization_code"},
            "application/json",
            {},
            400,
            "invalid_request",
        ),
        (
            {"grant_type": "authorization_code"},
            FORM,
            {"Authorization": "Basic " + base64.b64encode(b"id:secret").decode()},
            401,
            "invalid_client",
        ),
        (
            {"grant_type": "authorization_code"},
            FORM,
            {"Authorization": "Basic not-base64!"},
            401,
            "invalid_client",
        ),
        (
            {"grant_type": "authorization_code", "client_id": "nobody"},
            FORM,
            {},
            401,
            "invalid_client",
        ),
    ],
)
def test_the_token_endpoint_answers_errors_as_rfc_6749_asks(
    body, content_type, headers, status, error
) -> None:
    data = urlencode(body) if content_type == FORM else json.dumps(body)
    response = Client().post(
        "/api/v1/oauth/token", data=data, content_type=content_type, headers=headers
    )

    assert response.status_code == status
    assert response.json()["error"] == error
    if status == 401:
        assert response["WWW-Authenticate"] == 'Basic realm="OpenCuria"'
    assert Client().get("/api/v1/oauth/token").status_code == 405


def test_a_refused_token_request_logs_its_error_code_only() -> None:
    with rendered_logs() as logs:
        response = _token(
            Client(),
            {"grant_type": "authorization_code", "client_id": "nobody", "code": SECRET},
        )

    assert response.status_code == 401
    assert logs.event("oauth_token_refused")["code"] == "invalid_client"
    assert SECRET not in logs.text


def test_registration_takes_json_and_answers_201() -> None:
    http = Client()

    created = http.post(
        "/api/v1/oauth/register",
        data=json.dumps({"client_name": "Claude", "redirect_uris": [CLAUDE_CALLBACK]}),
        content_type="application/json",
    )
    bad_json = http.post(
        "/api/v1/oauth/register", data="{", content_type="application/json"
    )
    not_object = http.post(
        "/api/v1/oauth/register", data="[]", content_type="application/json"
    )
    bad_uri = http.post(
        "/api/v1/oauth/register",
        data=json.dumps({"redirect_uris": ["http://example.com/cb"]}),
        content_type="application/json",
    )

    assert created.status_code == 201
    assert OAuthClient.objects.get().client_id == created.json()["client_id"]
    assert bad_json.status_code == not_object.status_code == 400
    assert bad_json.json()["error"] == "invalid_client_metadata"
    assert bad_uri.json()["error"] == "invalid_redirect_uri"
    assert http.get("/api/v1/oauth/register").status_code == 405


def test_revocation_answers_200_for_any_token() -> None:
    http = Client()
    response = http.post(
        "/api/v1/oauth/revoke",
        data=urlencode({"token": "unknown", "client_id": "x"}),
        content_type=FORM,
    )
    wrong_body = http.post(
        "/api/v1/oauth/revoke", data="{}", content_type="application/json"
    )

    assert response.status_code == 200
    assert response.json() == {}
    assert wrong_body.status_code == 400
    assert http.get("/api/v1/oauth/revoke").status_code == 405


@pytest.mark.parametrize(
    ("endpoint", "method", "path", "content_type"),
    [
        ("authorize", "get", "/api/v1/oauth/authorize", None),
        ("token", "post", "/api/v1/oauth/token", FORM),
        ("register", "post", "/api/v1/oauth/register", "application/json"),
        ("revoke", "post", "/api/v1/oauth/revoke", FORM),
    ],
)
def test_each_endpoint_is_rate_limited_per_address(
    monkeypatch, endpoint, method, path, content_type
) -> None:
    monkeypatch.setitem(views._RATES, endpoint, "2/h")
    http = Client()

    def call():
        if method == "get":
            return http.get(path)
        return http.post(path, data="{}", content_type=content_type)

    answers = [call() for _ in range(3)]

    assert [answer.status_code for answer in answers][-1] == 429
    assert all(answer.status_code != 429 for answer in answers[:2])
    assert answers[-1].json()["error"] == "slow_down"
    assert int(answers[-1]["Retry-After"]) >= 1
