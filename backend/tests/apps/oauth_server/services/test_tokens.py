"""Tokens: code exchange with PKCE, rotating refresh, revocation, audience."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.oauth_server.errors import OAuthError
from apps.oauth_server.models import AuthorizationCode, OAuthGrant, OAuthToken
from apps.oauth_server.services.tokens import (
    TOUCH_INTERVAL,
    IssuedTokens,
    TokenService,
)
from tests.apps.accounts.factories import create_user
from tests.apps.oauth_server.conftest import PUBLIC_URL
from tests.apps.oauth_server.factories import (
    approved_code,
    document_client,
    registered_client,
)

pytestmark = pytest.mark.django_db

LOOPBACK = "http://localhost:4242/callback"


@pytest.fixture
def user() -> User:
    return create_user("tokens@example.com")


def _exchange(client, code: str, verifier: str, **extra: str) -> IssuedTokens:
    return TokenService().exchange_code(
        {
            "grant_type": "authorization_code",
            "client_id": client.client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": LOOPBACK,
            **extra,
        }
    )


def _refresh(client, refresh_token: str) -> IssuedTokens:
    return TokenService().refresh(
        {
            "grant_type": "refresh_token",
            "client_id": client.client_id,
            "refresh_token": refresh_token,
        }
    )


def _refused(error: str, call) -> OAuthError:
    with pytest.raises(OAuthError) as refused:
        call()
    assert refused.value.error == error
    return refused.value


def test_a_code_with_its_verifier_gets_tokens_for_a_new_grant(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)

    issued = _exchange(client, code, pair.verifier, resource=f"{PUBLIC_URL}/api/v1/mcp")

    grant = OAuthGrant.objects.get()
    assert (grant.user, grant.client, grant.scope) == (
        user,
        client,
        "mcp offline_access",
    )
    assert issued.access_token.startswith("oca_")
    assert issued.refresh_token.startswith("ocr_")
    assert issued.response() == {
        "access_token": issued.access_token,
        "token_type": "Bearer",
        "expires_in": 3600,
        "refresh_token": issued.refresh_token,
        "scope": "mcp offline_access",
    }
    # Only hashes are stored.
    stored = set(OAuthToken.objects.values_list("token_hash", flat=True))
    assert issued.access_token not in stored
    assert len(stored) == 2
    access = TokenService().authenticate(issued.access_token)
    assert access is not None
    assert (access.user, access.grant_id) == (user, grant.id)


@pytest.mark.parametrize(
    ("changes", "description"),
    [
        ({"code_verifier": "x" * 43}, "code_verifier"),
        ({"code_verifier": "short"}, "code_verifier"),
        ({"redirect_uri": "http://localhost:9999/callback"}, "redirect_uri"),
        ({"code": "unknown"}, "invalid or expired"),
        ({"code": ""}, "invalid or expired"),
    ],
)
def test_wrong_codes_verifiers_and_redirects_are_invalid_grants(
    user: User, changes, description
) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    form = {
        "grant_type": "authorization_code",
        "client_id": client.client_id,
        "code": code,
        "code_verifier": pair.verifier,
        "redirect_uri": LOOPBACK,
        **changes,
    }

    error = _refused("invalid_grant", lambda: TokenService().exchange_code(form))

    assert description in error.description
    assert not OAuthGrant.objects.exists()


def test_codes_belong_to_their_client_and_expire(user: User) -> None:
    client = document_client()
    other = registered_client()
    code, pair = approved_code(user, client)

    _refused("invalid_grant", lambda: _exchange(other, code, pair.verifier))
    error = _refused(
        "invalid_client",
        lambda: TokenService().exchange_code({"client_id": "nobody", "code": code}),
    )
    assert error.status == 401

    late, late_pair = approved_code(user, client)
    AuthorizationCode.objects.update(expires_at=timezone.now())
    _refused("invalid_grant", lambda: _exchange(client, late, late_pair.verifier))


def test_a_disabled_account_gets_no_tokens(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    User.objects.filter(id=user.id).update(is_active=False)

    error = _refused("invalid_grant", lambda: _exchange(client, code, pair.verifier))

    assert "disabled" in error.description


def test_a_code_used_twice_revokes_what_it_granted(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    issued = _exchange(client, code, pair.verifier)

    _refused("invalid_grant", lambda: _exchange(client, code, pair.verifier))

    assert OAuthGrant.objects.get().revoked_at is not None
    assert TokenService().authenticate(issued.access_token) is None


def test_refreshing_rotates_and_reusing_an_old_refresh_token_revokes(
    user: User,
) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    first = _exchange(client, code, pair.verifier)

    second = _refresh(client, first.refresh_token)

    assert second.refresh_token != first.refresh_token
    service = TokenService()
    assert service.authenticate(second.access_token) is not None
    # The old refresh token leaked: its reuse ends the whole grant.
    _refused("invalid_grant", lambda: _refresh(client, first.refresh_token))
    assert service.authenticate(second.access_token) is None
    assert service.authenticate(first.access_token) is None
    _refused("invalid_grant", lambda: _refresh(client, second.refresh_token))


@pytest.mark.parametrize("token", ["", "ocr_unknown"])
def test_unknown_refresh_tokens_are_invalid_grants(user: User, token: str) -> None:
    _refused("invalid_grant", lambda: _refresh(document_client(), token))


def test_refresh_tokens_need_their_client_and_an_active_grant(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    issued = _exchange(client, code, pair.verifier)

    _refused(
        "invalid_grant", lambda: _refresh(registered_client(), issued.refresh_token)
    )
    # An access token is no refresh token.
    _refused("invalid_grant", lambda: _refresh(client, issued.access_token))
    OAuthToken.objects.update(expires_at=timezone.now())
    _refused("invalid_grant", lambda: _refresh(client, issued.refresh_token))


def test_token_requests_for_other_resources_are_refused(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)

    _refused(
        "invalid_target",
        lambda: _exchange(client, code, pair.verifier, resource="https://x.test/mcp"),
    )


def test_revoking_a_token_ends_its_grant_only_for_its_client(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    issued = _exchange(client, code, pair.verifier)
    service = TokenService()

    service.revoke({"token": issued.access_token, "client_id": "someone-else"})
    service.revoke({"token": "unknown", "client_id": client.client_id})
    service.revoke({"client_id": client.client_id})
    assert service.authenticate(issued.access_token) is not None

    service.revoke({"token": issued.refresh_token, "client_id": client.client_id})
    assert service.authenticate(issued.access_token) is None


def test_access_tokens_are_checked_before_they_sign_in(user: User, settings) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    issued = _exchange(client, code, pair.verifier)
    service = TokenService()

    assert service.authenticate("kai_api-key") is None
    assert service.authenticate("oca_unknown") is None
    assert service.authenticate(issued.refresh_token) is None
    # The audience is the MCP endpoint of this installation's public URL.
    settings.PUBLIC_URL = "https://moved.example.com"
    assert service.authenticate(issued.access_token) is None
    settings.PUBLIC_URL = PUBLIC_URL
    User.objects.filter(id=user.id).update(is_active=False)
    assert service.authenticate(issued.access_token) is None
    User.objects.filter(id=user.id).update(is_active=True)
    OAuthToken.objects.update(expires_at=timezone.now())
    assert service.authenticate(issued.access_token) is None


def test_using_a_grant_records_its_last_use_now_and_then(user: User) -> None:
    client = document_client()
    code, pair = approved_code(user, client)
    issued = _exchange(client, code, pair.verifier)
    service = TokenService()

    service.authenticate(issued.access_token)
    first = OAuthGrant.objects.get().last_used_at
    service.authenticate(issued.access_token)
    assert OAuthGrant.objects.get().last_used_at == first

    assert first is not None
    OAuthGrant.objects.update(
        last_used_at=first - TOUCH_INTERVAL - timedelta(seconds=1)
    )
    service.authenticate(issued.access_token)
    later = OAuthGrant.objects.get().last_used_at
    assert later is not None
    assert later > first - TOUCH_INTERVAL
