"""MCP OAuth never waits unboundedly on, or holds locks across, outbound HTTP."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import uuid
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone

from apps.credentials import mcp_oauth, oauth_http
from apps.credentials.models import Credential, McpOAuthAuthorizationState
from apps.credentials.oauth_errors import OAuthError
from apps.credentials.services import CredentialOAuthSvc
from apps.credentials.tests.test_mcp_oauth import _registration, context  # noqa: F401
from apps.organizations.models import Membership
from common.public_egress import pinned_transport
from common.utils import decrypt_value, encrypt_value


@pytest.fixture
def drip_server():
    """Plain HTTP server that sends its status line one byte at a time."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    stop = threading.Event()

    def serve() -> None:
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                client, _ = listener.accept()
            except OSError:
                continue
            with client:
                client.recv(65536)
                for byte in b"HTTP/1.1 200 OK\r\nX: " + b"y" * 1000:
                    if stop.is_set():
                        break
                    try:
                        client.sendall(bytes([byte]))
                    except OSError:
                        break
                    time.sleep(0.05)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield listener.getsockname()[1]
    stop.set()
    thread.join(timeout=2)
    listener.close()


def test_pinned_deadline_bounds_a_dripping_response(drip_server: int) -> None:
    """Per-read timeouts alone never end; the deadline ends the request."""
    started = time.monotonic()
    transport = pinned_transport(
        "drip.test", ("127.0.0.1",), deadline=time.monotonic() + 0.5
    )
    with httpx.Client(transport=transport, timeout=10.0) as client:
        with pytest.raises(httpx.TimeoutException):
            client.get(f"http://drip.test:{drip_server}/")
    assert time.monotonic() - started < 3


def test_requests_carry_a_deadline_and_the_flow_budget_ends_them(monkeypatch):
    deadlines: list[float] = []

    def capture(host, addresses, *, ssl_context=None, deadline=None):
        deadlines.append(deadline)
        return httpx.MockTransport(lambda request: httpx.Response(200, json={}))

    monkeypatch.setattr(oauth_http, "pinned_transport", capture)
    monkeypatch.setattr(
        oauth_http, "_public_addresses", lambda host, port: ("93.184.216.34",)
    )

    before = time.monotonic()
    oauth_http.request("GET", "https://auth.example/metadata")
    after = time.monotonic()
    assert before < deadlines[0] <= after + oauth_http.REQUEST_SECONDS

    with oauth_http.flow_deadline(0.2):
        oauth_http.request("GET", "https://auth.example/metadata")
        assert deadlines[1] <= time.monotonic() + 0.2
        time.sleep(0.25)
        with pytest.raises(OAuthError, match="timed out"):
            oauth_http.request("GET", "https://auth.example/metadata")
    assert len(deadlines) == 2


def _start(context, monkeypatch):  # noqa: F811
    user, org, service, _, server, _ = context
    settings.MCP_OAUTH_CALLBACK_URL = "https://web.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://web.example/?settings=credentials"
    registration = _registration(server)
    monkeypatch.setattr(
        mcp_oauth,
        "_discover",
        lambda url: (
            {"scopes_supported": []},
            {"issuer": registration.issuer},
            "https://mcp.example",
        ),
    )
    monkeypatch.setattr(mcp_oauth, "_registration", lambda *args: registration)
    monkeypatch.setattr(
        oauth_http,
        "validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    auth_url, binding, _ = mcp_oauth.start_flow(
        user=user, organization=org, service=service, organization_credential=False
    )
    return parse_qs(urlparse(auth_url).query)["state"][0], binding


def _token() -> dict:
    return {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600}


@pytest.mark.django_db(transaction=True)
def test_callback_exchanges_the_code_outside_any_transaction(
    context,  # noqa: F811
    monkeypatch,
):
    user, _, service, _, _, _ = context
    state, binding = _start(context, monkeypatch)
    seen: list[bool] = []

    def post_token(*args, **kwargs):
        seen.append(connection.in_atomic_block)
        return _token()

    monkeypatch.setattr(mcp_oauth, "_post_token", post_token)

    credential_id = CredentialOAuthSvc().complete_authorization(
        raw_state=state, binding=binding, code="code"
    )

    assert seen == [False]
    stored = Credential.objects.get(pk=credential_id)
    assert json.loads(decrypt_value(stored.encrypted_value))["access_token"] == "a1"
    assert stored.user_id == user.id and stored.service_id == service.id


@pytest.mark.django_db(transaction=True)
def test_callback_revalidates_after_the_exchange(context, monkeypatch):  # noqa: F811
    user, org, _, _, _, _ = context
    state, binding = _start(context, monkeypatch)

    def post_token(*args, **kwargs):
        # The member leaves while the token endpoint answers.
        Membership.objects.filter(user=user, organization=org).delete()
        return _token()

    monkeypatch.setattr(mcp_oauth, "_post_token", post_token)

    with pytest.raises(Exception, match="changed"):
        CredentialOAuthSvc().complete_authorization(
            raw_state=state, binding=binding, code="code"
        )
    assert not Credential.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_starting_a_flow_purges_expired_and_consumed_states(
    context,  # noqa: F811
    monkeypatch,
):
    user, org, service, _, server, _ = context
    registration = _registration(server)
    now = timezone.now()

    def state(**values):
        return McpOAuthAuthorizationState.objects.create(
            state_hash=uuid.uuid4().hex,
            browser_binding_hash=uuid.uuid4().hex,
            encrypted_code_verifier=encrypt_value("v"),
            user=user,
            organization=org,
            service=service,
            server_url=server.url,
            resource=server.url,
            issuer=registration.issuer,
            registration=registration,
            redirect_uri=settings.MCP_OAUTH_CALLBACK_URL,
            **values,
        )

    expired = state(expires_at=now - timedelta(seconds=1))
    consumed = state(expires_at=now + timedelta(minutes=5), consumed_at=now)
    pending = state(expires_at=now + timedelta(minutes=5))

    _start(context, monkeypatch)

    remaining = set(McpOAuthAuthorizationState.objects.values_list("id", flat=True))
    assert pending.id in remaining and len(remaining) == 2
    assert expired.id not in remaining and consumed.id not in remaining


def _connected(context, *, expires_at: str, **grant) -> Credential:  # noqa: F811
    user, _, service, _, server, _ = context
    registration = _registration(server)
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


def _grant(credential: Credential) -> dict:
    credential.refresh_from_db()
    return json.loads(decrypt_value(credential.encrypted_value))


@pytest.mark.django_db(transaction=True)
def test_refresh_runs_outside_transactions_and_other_workers_keep_working(
    context,  # noqa: F811
    monkeypatch,
):
    _, _, service, _, server, _ = context
    expiring = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(context, expires_at=expiring)
    during: list[object] = []

    def post_token(*args, **kwargs):
        during.append(connection.in_atomic_block)
        # A second worker meanwhile neither blocks nor refreshes again.
        during.append(
            mcp_oauth.access_token_for_request(credential.id, service.id, server.url)
        )
        return {"access_token": "new", "refresh_token": "r1", "expires_in": 3600}

    monkeypatch.setattr(mcp_oauth, "_post_token", post_token)

    token = mcp_oauth.access_token_for_request(credential.id, service.id, server.url)

    assert token == "new"
    assert during == [False, "old"]
    grant = _grant(credential)
    assert grant["refresh_token"] == "r1"
    assert "refresh_lease_until" not in grant


@pytest.mark.django_db(transaction=True)
def test_refresh_never_overwrites_a_grant_that_changed_meanwhile(
    context,  # noqa: F811
    monkeypatch,
):
    _, _, service, _, server, _ = context
    credential = _connected(context, expires_at="2000-01-01T00:00:00+00:00")

    def post_token(*args, **kwargs):
        mcp_oauth.disconnect_credential(credential.id)
        return {"access_token": "new", "refresh_token": "r1", "expires_in": 3600}

    monkeypatch.setattr(mcp_oauth, "_post_token", post_token)

    assert (
        mcp_oauth.access_token_for_request(credential.id, service.id, server.url)
        is None
    )
    credential.refresh_from_db()
    assert credential.oauth_status == "disconnected"
    assert credential.encrypted_value == ""


@pytest.mark.django_db(transaction=True)
def test_failed_refresh_releases_its_lease(context, monkeypatch):  # noqa: F811
    _, _, service, _, server, _ = context
    credential = _connected(context, expires_at="2000-01-01T00:00:00+00:00")

    def fail(*args, **kwargs):
        raise OAuthError("OAuth endpoint request timed out")

    monkeypatch.setattr(mcp_oauth, "_post_token", fail)

    assert (
        mcp_oauth.access_token_for_request(credential.id, service.id, server.url)
        is None
    )
    grant = _grant(credential)
    assert "refresh_lease_until" not in grant
    assert credential.oauth_status == "connected"

    monkeypatch.setattr(
        mcp_oauth,
        "_post_token",
        lambda *args, **kwargs: {"access_token": "new", "expires_in": 60},
    )
    assert (
        mcp_oauth.access_token_for_request(credential.id, service.id, server.url)
        == "new"
    )


@pytest.mark.django_db(transaction=True)
def test_expired_token_waits_for_the_running_refresh(
    context,  # noqa: F811
    monkeypatch,
):
    _, _, service, _, server, _ = context
    lease = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(
        context,
        expires_at="2000-01-01T00:00:00+00:00",
        refresh_lease_until=lease,
    )
    monkeypatch.setattr(mcp_oauth, "REFRESH_POLL_SECONDS", 0.05)

    def unexpected(*args, **kwargs):
        raise AssertionError("a second refresh must not start")

    monkeypatch.setattr(mcp_oauth, "_post_token", unexpected)

    async def scenario() -> str | None:
        waiting = asyncio.create_task(
            mcp_oauth.resolve_access_token(credential.id, service.id, server.url)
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
def test_waiting_for_a_stuck_refresh_is_bounded(context, monkeypatch):  # noqa: F811
    _, _, service, _, server, _ = context
    lease = (timezone.now() + timedelta(seconds=30)).isoformat()
    credential = _connected(
        context,
        expires_at="2000-01-01T00:00:00+00:00",
        refresh_lease_until=lease,
    )
    monkeypatch.setattr(mcp_oauth, "REFRESH_POLL_SECONDS", 0.05)
    monkeypatch.setattr(mcp_oauth, "REFRESH_WAIT_SECONDS", 0.3)

    started = time.monotonic()
    token = asyncio.run(
        mcp_oauth.resolve_access_token(credential.id, service.id, server.url)
    )

    assert token is None
    assert time.monotonic() - started < 3
