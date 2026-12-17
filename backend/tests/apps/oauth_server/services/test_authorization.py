"""Authorization requests: checked, shown to the user, answered with a code."""

from __future__ import annotations

import uuid
from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.oauth_server.models import AuthorizationCode, AuthorizationRequest
from apps.oauth_server.services import authorization
from apps.oauth_server.services.authorization import (
    AuthorizationService,
    granted_scope,
)
from common.exceptions import NotFoundError
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.conftest import PUBLIC_URL
from tests.apps.oauth_server.factories import (
    CLAUDE_CALLBACK,
    authorize_params,
    document_client,
    pkce,
    query_of,
    registered_client,
)

pytestmark = pytest.mark.django_db

LOOPBACK = "http://localhost:4242/callback"


@pytest.fixture
def user() -> User:
    return create_user("consent@example.com")


def _request_id(url: str) -> uuid.UUID:
    assert url.startswith(f"{PUBLIC_URL}/oauth/authorize?request=")
    return uuid.UUID(query_of(url)["request"])


def test_a_valid_request_waits_on_the_consent_page() -> None:
    client = document_client()
    pair = pkce()

    url = AuthorizationService().start(
        authorize_params(client, LOOPBACK, pair.challenge)
    )

    request = AuthorizationRequest.objects.get(id=_request_id(url))
    assert request.client == client
    assert request.redirect_uri == LOOPBACK
    assert request.state == "client-state"
    assert request.code_challenge == pair.challenge
    assert request.scope == "mcp offline_access"
    assert request.resource == f"{PUBLIC_URL}/api/v1/mcp"


def test_consent_shows_who_asks_and_where_the_browser_returns() -> None:
    service = AuthorizationService()
    documented = document_client()
    registered = registered_client()

    claude_code = service.consent(
        _request_id(
            service.start(authorize_params(documented, LOOPBACK, pkce().challenge))
        )
    )
    claude = service.consent(
        _request_id(
            service.start(
                authorize_params(registered, CLAUDE_CALLBACK, pkce().challenge)
            )
        )
    )

    assert (claude_code.client_name, claude_code.client_host) == (
        "Claude Code",
        "claude.ai",
    )
    assert claude_code.redirect_host == "localhost"
    assert claude_code.loopback_only is True
    assert claude_code.scopes == ["mcp", "offline_access"]
    assert (claude.client_name, claude.client_host) == ("Claude", None)
    assert claude.redirect_host == "claude.ai"
    assert claude.loopback_only is False


@pytest.mark.parametrize(
    "params",
    [
        {"client_id": "ocdcr_unknown"},
        {"redirect_uri": "https://evil.example/callback"},
        {"redirect_uri": ""},
    ],
)
def test_untrusted_clients_and_redirects_never_go_back_to_the_client(params) -> None:
    client = document_client()

    url = AuthorizationService().start(
        {**authorize_params(client, LOOPBACK, pkce().challenge), **params}
    )

    assert urlsplit(url).netloc == "opencuria.example.com"
    assert query_of(url)["error"]
    assert not AuthorizationRequest.objects.exists()


def test_a_single_registered_redirect_is_the_default() -> None:
    client = registered_client()

    url = AuthorizationService().start(
        {
            **authorize_params(client, CLAUDE_CALLBACK, pkce().challenge),
            "redirect_uri": "",
        }
    )

    assert AuthorizationRequest.objects.get(id=_request_id(url)).redirect_uri == (
        CLAUDE_CALLBACK
    )


@pytest.mark.parametrize(
    ("params", "error"),
    [
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"code_challenge_method": ""}, "invalid_request"),
        ({"code_challenge": "too-short"}, "invalid_request"),
        ({"resource": "https://other.example.com/mcp"}, "invalid_target"),
    ],
)
def test_bad_requests_of_trusted_clients_go_back_with_an_error(params, error) -> None:
    client = document_client()

    url = AuthorizationService().start(
        {**authorize_params(client, LOOPBACK, pkce().challenge), **params}
    )

    assert url.startswith(f"{LOOPBACK}?")
    answer = query_of(url)
    assert answer["error"] == error
    assert answer["state"] == "client-state"
    assert answer["iss"] == PUBLIC_URL
    assert not AuthorizationRequest.objects.exists()


def test_requests_without_resource_get_the_mcp_endpoint() -> None:
    client = document_client()
    params = authorize_params(client, LOOPBACK, pkce().challenge)
    del params["resource"]

    url = AuthorizationService().start(params)

    request = AuthorizationRequest.objects.get(id=_request_id(url))
    assert request.resource == f"{PUBLIC_URL}/api/v1/mcp"


@pytest.mark.parametrize(
    ("requested", "granted"),
    [
        ("", "mcp"),
        ("mcp", "mcp"),
        ("offline_access mcp", "mcp offline_access"),
        ("openid profile", "mcp"),
    ],
)
def test_grants_get_mcp_access_plus_offline_access_when_asked(
    requested, granted
) -> None:
    assert granted_scope(requested) == granted


def test_approval_sends_a_single_use_code_back(user: User) -> None:
    client = document_client()
    service = AuthorizationService()
    request_id = _request_id(
        service.start(authorize_params(client, LOOPBACK, pkce().challenge))
    )

    url = service.decide(request_id, user, approve=True)

    answer = query_of(url)
    assert url.startswith(f"{LOOPBACK}?")
    assert answer["state"] == "client-state"
    assert answer["iss"] == PUBLIC_URL
    code = AuthorizationCode.objects.get()
    assert code.user == user
    assert code.code_hash != answer["code"]  # stored as a hash only
    assert code.expires_at <= timezone.now() + timedelta(minutes=5)
    with pytest.raises(NotFoundError):
        service.decide(request_id, user, approve=True)


def test_denial_tells_the_client_and_issues_nothing(user: User) -> None:
    client = document_client()
    service = AuthorizationService()
    request_id = _request_id(
        service.start(authorize_params(client, LOOPBACK, pkce().challenge))
    )

    answer = query_of(service.decide(request_id, user, approve=False))

    assert answer["error"] == "access_denied"
    assert answer["state"] == "client-state"
    assert not AuthorizationCode.objects.exists()


def test_expired_and_unknown_requests_are_not_found(user: User) -> None:
    client = document_client()
    service = AuthorizationService()
    request_id = _request_id(
        service.start(authorize_params(client, LOOPBACK, pkce().challenge))
    )
    AuthorizationRequest.objects.update(expires_at=timezone.now())

    for unknown in (request_id, uuid.uuid4()):
        with pytest.raises(NotFoundError):
            service.consent(unknown)
        with pytest.raises(NotFoundError):
            service.decide(unknown, user, approve=True)


def test_a_lost_race_between_two_decisions_issues_one_code(user, monkeypatch) -> None:
    client = document_client()
    service = AuthorizationService()
    request_id = _request_id(
        service.start(authorize_params(client, LOOPBACK, pkce().challenge))
    )
    monkeypatch.setattr(
        authorization.AuthorizationRepository, "delete_request", lambda _request: False
    )

    with pytest.raises(NotFoundError):
        service.decide(request_id, user, approve=True)
    assert not AuthorizationCode.objects.exists()
