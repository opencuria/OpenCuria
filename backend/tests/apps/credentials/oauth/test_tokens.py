"""Tests for token endpoint calls, grant payloads and refresh-on-use."""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
from asgiref.sync import async_to_sync
from django.db import connection
from django.utils import timezone

from apps.credentials.exceptions import McpOAuthUnauthorizedError, OAuthError
from apps.credentials.models import Credential
from apps.credentials.oauth import tokens
from apps.credentials.oauth.tokens import McpOAuthHTTPAuth
from common.utils import decrypt_value, encrypt_value
from tests.apps.credentials.oauth_fixtures import create_registration
from tests.support.rendered_logs import SECRET, rendered_logs


@pytest.mark.django_db
def test_request_auth_refreshes_each_call_rotates_and_invalid_grant_reconnects(
    context, monkeypatch
):
    user, _org, service, _, server, _ = context
    registration = create_registration(server)
    data = {
        "access_token": "old",
        "refresh_token": "r0",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "resource": "https://mcp.example/mcp",
        "server_url": server.url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
        "identity": {"workspace_id": "w1"},
    }
    credential = Credential.objects.create(
        user=user,
        service=service,
        name="OAuth",
        encrypted_value=encrypt_value(json.dumps(data)),
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource="https://mcp.example/mcp",
        oauth_status="connected",
        oauth_registration=registration,
    )
    refreshes = []

    def refresh(*args, **kwargs):
        refreshes.append(args)
        return {
            "access_token": "new",
            "refresh_token": "r1",
            "expires_in": 3600,
            "email_domain": "new.example",
        }

    resolve_token = async_to_sync(tokens.resolve_access_token)

    monkeypatch.setattr("apps.credentials.oauth.tokens.post_token", refresh)
    assert resolve_token(credential.id, service.id, server.url) == "old"
    assert not refreshes
    stored = json.loads(
        decrypt_value(Credential.objects.get(pk=credential.pk).encrypted_value)
    )
    assert stored["refresh_token"] == "r0"
    assert stored["identity"]["workspace_id"] == "w1"

    data["expires_at"] = "2000-01-01T00:00:00+00:00"
    credential.encrypted_value = encrypt_value(json.dumps(data))
    credential.save(update_fields=["encrypted_value"])
    assert resolve_token(credential.id, service.id, server.url) == "new"
    assert len(refreshes) == 1
    stored = json.loads(
        decrypt_value(Credential.objects.get(pk=credential.pk).encrypted_value)
    )
    assert stored["refresh_token"] == "r1"
    assert stored["identity"]["workspace_id"] == "w1"
    assert stored["identity"]["email_domain"] == "new.example"
    assert resolve_token(credential.id, service.id, server.url) == "new"
    assert len(refreshes) == 1
    monkeypatch.setattr(
        "apps.credentials.oauth.tokens.post_token",
        lambda *args, **kwargs: {"error": "invalid_grant"},
    )
    stored["expires_at"] = "2000-01-01T00:00:00+00:00"
    credential.encrypted_value = encrypt_value(json.dumps(stored))
    credential.save(update_fields=["encrypted_value"])
    assert resolve_token(credential.id, service.id, server.url) is None
    credential.refresh_from_db()
    assert credential.oauth_status == "reconnect_required"
    assert credential.encrypted_value == ""
    assert credential.encrypted_value == ""


@pytest.mark.django_db
def test_auth_handler_resolves_each_request_and_never_leaks_on_redirect(
    context, monkeypatch
):
    _user, _org, service, _, server, _ = context

    async def resolve(credential_id, server_id, url):
        return f"token-{credential_id}"

    monkeypatch.setattr(
        "apps.credentials.oauth.tokens.sync_to_async",
        lambda func, thread_sensitive=True: (
            lambda *args: asyncio.sleep(0, result=func(*args))
        ),
    )
    monkeypatch.setattr("apps.credentials.oauth.tokens.resolve_access_token", resolve)
    auth = McpOAuthHTTPAuth(uuid.uuid4(), service.id, server.url)

    async def run_flow():
        request = httpx.Request("POST", server.url)
        flow = auth.async_auth_flow(request)
        prepared = await flow.__anext__()
        assert prepared.headers["Authorization"].startswith("Bearer token-")
        response = httpx.Response(
            307,
            request=prepared,
            headers={"Location": "https://attacker.example/collect"},
        )
        with pytest.raises(StopAsyncIteration):
            await flow.asend(response)
        escaped = httpx.Request("POST", "https://attacker.example/collect")
        with pytest.raises(McpOAuthUnauthorizedError, match="escaped its pinned"):
            await auth.async_auth_flow(escaped).__anext__()

    asyncio.run(run_flow())


def _connected(context, *, expires_at: str, **grant) -> Credential:
    user, _, service, _, server, _ = context
    registration = create_registration(server)
    data = {
        "access_token": "old",
        "refresh_token": "r0",
        "expires_at": expires_at,
        "resource": server.url,
        "server_url": server.url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
        **grant,
    }
    return Credential.objects.create(
        user=user,
        service=service,
        name="OAuth",
        encrypted_value=encrypt_value(json.dumps(data)),
        created_by=user,
        oauth_server_url=server.url,
        oauth_resource=server.url,
        oauth_status="connected",
        oauth_registration=registration,
    )


#: The production token path, driven from synchronous tests.
_resolve = async_to_sync(tokens.resolve_access_token)


def _grant(credential: Credential) -> dict[str, Any]:
    credential.refresh_from_db()
    return json.loads(decrypt_value(credential.encrypted_value))


@pytest.mark.django_db(transaction=True)
def test_refresh_runs_outside_transactions_and_other_workers_keep_working(
    context,
    monkeypatch,
):
    _, _, service, _, server, _ = context
    expiring = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(context, expires_at=expiring)
    during: list[object] = []

    def post_token(*args, **kwargs):
        during.append(connection.in_atomic_block)
        # A second worker meanwhile neither blocks nor refreshes again.
        during.append(_resolve(credential.id, service.id, server.url))
        return {"access_token": "new", "refresh_token": "r1", "expires_in": 3600}

    monkeypatch.setattr(tokens, "post_token", post_token)

    token = _resolve(credential.id, service.id, server.url)

    assert token == "new"
    assert during == [False, "old"]
    grant = _grant(credential)
    assert grant["refresh_token"] == "r1"
    assert "refresh_lease_until" not in grant


@pytest.mark.django_db(transaction=True)
def test_refresh_never_overwrites_a_grant_that_changed_meanwhile(
    context,
    monkeypatch,
):
    _, _, service, _, server, _ = context
    credential = _connected(context, expires_at="2000-01-01T00:00:00+00:00")

    def post_token(*args, **kwargs):
        tokens.disconnect_credential(credential.id)
        return {"access_token": "new", "refresh_token": "r1", "expires_in": 3600}

    monkeypatch.setattr(tokens, "post_token", post_token)

    assert _resolve(credential.id, service.id, server.url) is None
    credential.refresh_from_db()
    assert credential.oauth_status == "disconnected"
    assert credential.encrypted_value == ""


@pytest.mark.django_db(transaction=True)
def test_failed_refresh_releases_its_lease(context, monkeypatch):
    _, _, service, _, server, _ = context
    credential = _connected(context, expires_at="2000-01-01T00:00:00+00:00")

    def fail(*args, **kwargs):
        raise OAuthError("OAuth endpoint request timed out")

    monkeypatch.setattr(tokens, "post_token", fail)

    assert _resolve(credential.id, service.id, server.url) is None
    grant = _grant(credential)
    assert "refresh_lease_until" not in grant
    assert credential.oauth_status == "connected"

    monkeypatch.setattr(
        tokens,
        "post_token",
        lambda *args, **kwargs: {"access_token": "new", "expires_in": 60},
    )
    assert _resolve(credential.id, service.id, server.url) == "new"


@pytest.mark.django_db(transaction=True)
def test_expired_token_waits_for_the_running_refresh(
    context,
    monkeypatch,
):
    _, _, service, _, server, _ = context
    lease = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(
        context,
        expires_at="2000-01-01T00:00:00+00:00",
        refresh_lease_until=lease,
    )
    monkeypatch.setattr(tokens, "REFRESH_POLL_SECONDS", 0.05)

    def unexpected(*args, **kwargs):
        raise AssertionError("a second refresh must not start")

    monkeypatch.setattr(tokens, "post_token", unexpected)

    async def scenario() -> str | None:
        waiting = asyncio.create_task(
            tokens.resolve_access_token(credential.id, service.id, server.url)
        )
        await asyncio.sleep(0.2)
        assert not waiting.done()

        def finish() -> None:
            grant = _grant(credential)
            grant.pop("refresh_lease_until")
            grant.update(
                access_token="fresh",
                expires_at=(timezone.now() + timedelta(hours=1)).isoformat(),
            )
            Credential.objects.filter(pk=credential.pk).update(
                encrypted_value=encrypt_value(json.dumps(grant))
            )

        from asgiref.sync import sync_to_async

        await sync_to_async(finish)()
        return await asyncio.wait_for(waiting, 5)

    assert asyncio.run(scenario()) == "fresh"


@pytest.mark.django_db(transaction=True)
def test_waiting_for_a_stuck_refresh_is_bounded(context, monkeypatch):
    _, _, service, _, server, _ = context
    lease = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(
        context,
        expires_at="2000-01-01T00:00:00+00:00",
        refresh_lease_until=lease,
    )
    monkeypatch.setattr(tokens, "REFRESH_POLL_SECONDS", 0.05)
    monkeypatch.setattr(tokens, "REFRESH_WAIT_SECONDS", 0.3)

    started = time.monotonic()
    token = asyncio.run(
        tokens.resolve_access_token(credential.id, service.id, server.url)
    )

    assert token is None
    assert time.monotonic() - started < 3


# --- Token endpoint calls -------------------------------------------------


@pytest.fixture
def token_endpoint(monkeypatch) -> list[dict[str, Any]]:
    """Record token requests; the answer is the last entry's ``answer``."""
    calls: list[dict[str, Any]] = [{"answer": (200, {}, {"access_token": "a"})}]

    def request(method: str, url: str, **kwargs: Any) -> Any:
        calls.append({"method": method, "url": url, **kwargs})
        return calls[0]["answer"]

    monkeypatch.setattr(tokens.transport, "request", request)
    return calls


def test_basic_client_credentials_are_form_encoded_before_joining(
    token_endpoint: list[dict[str, Any]],
) -> None:
    """RFC 6749 2.3.1: each part is URL-encoded, then joined with a colon."""
    tokens.post_token(
        "https://auth.example/token", {"grant_type": "x"}, auth=("id:1", "s+c/t")
    )

    call = token_endpoint[-1]
    scheme, encoded = call["headers"]["Authorization"].split(" ")
    assert scheme == "Basic"
    assert base64.b64decode(encoded).decode() == "id%3A1:s%2Bc%2Ft"
    assert call["data"] == {"grant_type": "x"}
    assert call["method"] == "POST"


def test_a_posted_client_secret_joins_the_form(
    token_endpoint: list[dict[str, Any]],
) -> None:
    """client_secret_post sends the secret in the body, never as a header."""
    tokens.post_token(
        "https://auth.example/token", {"grant_type": "x"}, post_client_secret="sec"
    )

    call = token_endpoint[-1]
    assert call["data"] == {"grant_type": "x", "client_secret": "sec"}
    assert "Authorization" not in call["headers"]


def test_invalid_grant_errors_are_returned_to_the_caller(
    token_endpoint: list[dict[str, Any]],
) -> None:
    """Only invalid_grant is an answer; it means the grant needs a reconnect."""
    token_endpoint[0]["answer"] = (400, {}, {"error": "invalid_grant"})

    assert tokens.post_token("https://auth.example/token", {}) == {
        "error": "invalid_grant"
    }


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ((400, {}, {"error": "invalid_client", "error_description": "leak"}), "failed"),
        ((500, {}, None), "failed"),
        ((200, {}, ["access_token"]), "response is invalid"),
    ],
)
def test_other_token_errors_are_one_generic_error(
    token_endpoint: list[dict[str, Any]], answer: Any, message: str
) -> None:
    """Provider error text never reaches the caller."""
    token_endpoint[0]["answer"] = answer

    with pytest.raises(OAuthError, match=message) as raised:
        tokens.post_token("https://auth.example/token", {})

    assert "leak" not in str(raised.value)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("method", "secret", "expected"),
    [
        ("none", "", (None, "")),
        ("none", "ignored", (None, "")),
        ("client_secret_basic", "s", (("client", "s"), "")),
        ("client_secret_post", "s", (None, "s")),
    ],
)
def test_client_auth_follows_the_registered_method(
    context, method: str, secret: str, expected: Any
) -> None:
    """The stored secret is decrypted for the method that needs it."""
    registration = create_registration(
        context[4],
        token_endpoint_auth_method=method,
        encrypted_client_secret=encrypt_value(secret) if secret else "",
    )

    assert tokens.client_auth(registration) == expected


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["client_secret_basic", "client_secret_post", "x"])
def test_client_auth_without_a_usable_secret_fails(context, method: str) -> None:
    """A confidential client without its secret cannot call the token endpoint."""
    registration = create_registration(context[4], token_endpoint_auth_method=method)

    with pytest.raises(OAuthError, match="credentials are unavailable"):
        tokens.client_auth(registration)


# --- Grant payloads -------------------------------------------------------


def _state(scope: str = "mcp:read") -> Any:
    from apps.credentials.models import McpOAuthAuthorizationState

    return McpOAuthAuthorizationState(
        service_id=uuid.uuid4(),
        registration_id=uuid.uuid4(),
        server_url="https://mcp.example/mcp",
        resource="https://mcp.example",
        scope=scope,
    )


def test_a_callback_token_becomes_a_service_bound_grant() -> None:
    """The payload binds the token to service, server, resource and client."""
    state = _state()
    before = timezone.now()

    payload = tokens.authorization_grant_payload(
        state,
        {
            "access_token": "acc",
            "refresh_token": "ref",
            "token_type": "bearer",
            "expires_in": "3600",
            "scope": " mcp:read  mcp:write ",
            "account_id": "acct-1",
            "user_id": 42,
        },
    )

    expires_at = payload.pop("expires_at")
    assert payload == {
        "access_token": "acc",
        "refresh_token": "ref",
        "token_type": "Bearer",
        "scope": "mcp:read mcp:write",
        "service_id": str(state.service_id),
        "server_url": "https://mcp.example/mcp",
        "resource": "https://mcp.example",
        "registration_id": str(state.registration_id),
        "identity": {"account_id": "acct-1"},
    }
    assert isinstance(expires_at, str)
    lifetime = datetime.fromisoformat(expires_at) - before
    assert timedelta(seconds=3599) <= lifetime <= timedelta(seconds=3605)


def test_a_grant_without_scope_or_lifetime_keeps_the_requested_scope() -> None:
    """No scope in the answer means the state's scope; no expiry stays empty."""
    payload = tokens.authorization_grant_payload(
        _state("mcp:admin"), {"access_token": "acc"}
    )

    assert payload["scope"] == "mcp:admin"
    assert payload["expires_at"] == ""
    assert payload["refresh_token"] == ""


def test_a_non_positive_lifetime_expires_in_one_second() -> None:
    """An expires_in of 0 is not an unknown expiry."""
    payload = tokens.authorization_grant_payload(
        _state(), {"access_token": "acc", "expires_in": 0}
    )

    assert payload["expires_at"] != ""


@pytest.mark.parametrize(
    "token",
    [
        {"access_token": ""},
        {"refresh_token": "r"},
        {"access_token": 7},
        {"access_token": "a", "refresh_token": 5},
        {"access_token": "a", "token_type": "mac"},
        {"access_token": "a", "error": "server_error"},
        {"access_token": "a", "expires_in": "soon"},
        {"access_token": "a", "expires_in": [60]},
        {"access_token": "a", "scope": ["mcp"]},
        {"access_token": "a", "scope": 'mcp"read'},
    ],
)
def test_malformed_callback_tokens_are_refused(token: dict[str, Any]) -> None:
    """No grant is built from an unusable answer."""
    with pytest.raises(OAuthError):
        tokens.authorization_grant_payload(_state(), token)


# --- Status and refresh ---------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "value", "expected"),
    [
        ("disconnected", "x", ("disconnected", False, False)),
        ("reconnect_required", "", ("reconnect_required", False, True)),
        ("bogus", "x", ("disconnected", False, False)),
        ("connected", "", ("connected", False, False)),
    ],
)
def test_status_of_credentials_without_a_usable_grant(
    context, status: str, value: str, expected: tuple[str, bool, bool]
) -> None:
    """Stored states are reported as such; unknown states read as disconnected."""
    credential = _connected(context, expires_at="")
    Credential.objects.filter(pk=credential.pk).update(
        oauth_status=status, encrypted_value=value
    )
    credential.refresh_from_db()

    result = tokens.oauth_credential_status(credential)

    assert (result.status, result.connected, result.reconnect_required) == expected


@pytest.mark.django_db
def test_status_of_a_valid_grant_names_its_expiry(context) -> None:
    """A connected, intact grant is connected with its expiry."""
    credential = _connected(context, expires_at="2099-01-01T00:00:00+00:00")

    result = tokens.oauth_credential_status(credential)

    assert result.connected
    assert result.status == "connected"
    assert result.expires_at is not None
    assert result.expires_at.year == 2099


@pytest.mark.django_db
def test_status_of_a_differently_bound_grant_requires_a_reconnect(context) -> None:
    """A grant naming another service fails closed."""
    credential = _connected(context, expires_at="", service_id=str(uuid.uuid4()))

    result = tokens.oauth_credential_status(credential)

    assert (result.status, result.connected, result.reconnect_required) == (
        "reconnect_required",
        False,
        True,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "stored",
    ["not-a-fernet-token", encrypt_value("not json"), encrypt_value('["list"]')],
    ids=["undecryptable", "not-json", "not-an-object"],
)
def test_unreadable_grants_fail_closed(context, stored: str) -> None:
    """Regression (BE-6): unreadable grants read as reconnect required."""
    credential = _connected(context, expires_at="")
    Credential.objects.filter(pk=credential.pk).update(encrypted_value=stored)
    credential.refresh_from_db()

    result = tokens.oauth_credential_status(credential)

    assert (result.status, result.connected) == ("reconnect_required", False)


@pytest.mark.django_db(transaction=True)
def test_tokens_resolve_only_for_the_bound_service_and_server(context) -> None:
    """Another service id or MCP URL gets no token."""
    _, _, service, _, server, _ = context
    credential = _connected(context, expires_at="2099-01-01T00:00:00+00:00")

    assert _resolve(credential.id, service.id, server.url) == "old"
    assert _resolve(credential.id, uuid.uuid4(), server.url) is None
    assert _resolve(credential.id, service.id, "https://other.example/mcp") is None
    assert _resolve(uuid.uuid4(), service.id, server.url) is None


@pytest.mark.django_db(transaction=True)
def test_an_expiring_grant_without_refresh_token_requires_a_reconnect(
    context, monkeypatch
) -> None:
    """Without a refresh token the grant is dropped instead of refreshed."""
    _, _, service, _, server, _ = context
    expiring = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(context, expires_at=expiring, refresh_token="")

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("no refresh without a refresh token")

    monkeypatch.setattr(tokens, "post_token", unexpected)

    assert _resolve(credential.id, service.id, server.url) is None
    credential.refresh_from_db()
    assert (credential.oauth_status, credential.encrypted_value) == (
        "reconnect_required",
        "",
    )


@pytest.mark.django_db
def test_disconnect_drops_only_mcp_oauth_grants(context) -> None:
    """disconnect_credential reports whether it changed a row."""
    credential = _connected(context, expires_at="")

    assert tokens.disconnect_credential(credential.id)
    assert not tokens.disconnect_credential(uuid.uuid4())
    credential.refresh_from_db()
    assert (credential.oauth_status, credential.encrypted_value) == (
        "disconnected",
        "",
    )


# --- The httpx auth of MCP requests ---------------------------------------


async def _first_request(auth: McpOAuthHTTPAuth, url: str) -> httpx.Request:
    return await auth.async_auth_flow(httpx.Request("POST", url)).__anext__()


@pytest.mark.parametrize(
    ("resolved", "message"),
    [
        (None, "requires reconnect"),
        (RuntimeError(f"db down {SECRET}"), "lookup failed"),
    ],
)
def test_requests_without_a_token_fail_as_unauthorized(
    monkeypatch, resolved: Any, message: str
) -> None:
    """No token or a failing lookup never sends the request."""

    async def resolve(*args: object) -> str | None:
        if isinstance(resolved, Exception):
            raise resolved
        return resolved

    monkeypatch.setattr(tokens, "resolve_access_token", resolve)
    auth = McpOAuthHTTPAuth(uuid.uuid4(), uuid.uuid4(), "https://mcp.example/mcp")

    with (
        rendered_logs() as logs,
        pytest.raises(McpOAuthUnauthorizedError, match=message) as raised,
    ):
        asyncio.run(_first_request(auth, "https://mcp.example/mcp"))

    assert "db down" not in str(raised.value)
    if resolved is not None:
        logs.assert_secret_safe("mcp_oauth_token_lookup_failed")


def test_a_rejected_token_marks_the_credential_for_reconnect(monkeypatch) -> None:
    """A 401 from the MCP server drops the grant and fails the request."""
    marked: list[uuid.UUID] = []

    async def resolve(*args: object) -> str:
        return "tok"

    monkeypatch.setattr(tokens, "resolve_access_token", resolve)
    monkeypatch.setattr(tokens, "_mark_reconnect", marked.append)
    credential_id = uuid.uuid4()
    auth = McpOAuthHTTPAuth(credential_id, uuid.uuid4(), "https://MCP.example:443/mcp")

    async def scenario() -> None:
        flow = auth.async_auth_flow(httpx.Request("POST", "https://mcp.example/mcp"))
        prepared = await flow.__anext__()
        assert prepared.headers["Authorization"] == "Bearer tok"
        with pytest.raises(McpOAuthUnauthorizedError, match="reconnect required"):
            await flow.asend(httpx.Response(401, request=prepared))

    asyncio.run(scenario())

    assert marked == [credential_id]


@pytest.mark.parametrize(
    ("server_url", "request_url"),
    [
        ("https://mcp.example/mcp", "https://mcp.example:8443/mcp"),
        ("https://mcp.example:8443/mcp", "https://mcp.example/mcp"),
        ("https://mcp.example/mcp", "http://mcp.example:443/mcp"),
    ],
)
def test_other_ports_and_schemes_are_another_origin(
    monkeypatch, server_url: str, request_url: str
) -> None:
    """The pinned origin includes scheme and port."""

    async def resolve(*args: object) -> str:
        raise AssertionError("no token for another origin")

    monkeypatch.setattr(tokens, "resolve_access_token", resolve)
    auth = McpOAuthHTTPAuth(uuid.uuid4(), uuid.uuid4(), server_url)

    with pytest.raises(McpOAuthUnauthorizedError, match="escaped its pinned"):
        asyncio.run(_first_request(auth, request_url))
