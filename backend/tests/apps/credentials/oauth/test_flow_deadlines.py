"""MCP OAuth never waits unboundedly on, or holds locks across, outbound HTTP."""

from __future__ import annotations

import json
import socket
import threading
import time
import uuid
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from django.conf import settings
from django.db import connection
from django.utils import timezone

from apps.credentials.exceptions import OAuthError
from apps.credentials.models import Credential, McpOAuthAuthorizationState
from apps.credentials.oauth import flow, tokens, transport
from apps.credentials.oauth.service import CredentialOAuthSvc
from apps.organizations.models import Membership
from common.public_egress import pinned_transport
from common.utils import decrypt_value, encrypt_value
from tests.apps.credentials.oauth_fixtures import create_registration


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
                    stop.wait(0.05)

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
    with (
        httpx.Client(transport=transport, timeout=10.0) as client,
        pytest.raises(httpx.TimeoutException),
    ):
        client.get(f"http://drip.test:{drip_server}/")
    assert time.monotonic() - started < 3


def test_requests_carry_a_deadline_and_the_flow_budget_ends_them(monkeypatch):
    deadlines: list[float] = []

    def capture(host, addresses, *, ssl_context=None, deadline: float):
        deadlines.append(deadline)
        return httpx.MockTransport(lambda request: httpx.Response(200, json={}))

    monkeypatch.setattr(transport, "pinned_transport", capture)
    monkeypatch.setattr(
        transport, "_public_addresses", lambda host, port: ("93.184.216.34",)
    )

    before = time.monotonic()
    transport.request("GET", "https://auth.example/metadata")
    after = time.monotonic()
    assert before < deadlines[0] <= after + transport.REQUEST_SECONDS

    clock = [time.monotonic()]
    monkeypatch.setattr(transport, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    with transport.flow_deadline(0.2):
        transport.request("GET", "https://auth.example/metadata")
        assert deadlines[1] == clock[0] + 0.2
        clock[0] += 0.2
        with pytest.raises(OAuthError, match="timed out"):
            transport.request("GET", "https://auth.example/metadata")
    assert len(deadlines) == 2


def _start(context, monkeypatch):
    user, org, service, _, server, _ = context
    settings.MCP_OAUTH_CALLBACK_URL = "https://web.example/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = "https://web.example/?settings=credentials"
    registration = create_registration(server)
    monkeypatch.setattr(
        flow,
        "discover",
        lambda url: (
            {"scopes_supported": []},
            {"issuer": registration.issuer},
            "https://mcp.example",
        ),
    )
    monkeypatch.setattr(flow, "register_client", lambda *args: registration)
    monkeypatch.setattr(
        transport,
        "validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    auth_url, binding, _ = flow.start_flow(
        flow.FlowTarget(
            user=user, organization=org, service=service, organization_credential=False
        )
    )
    return parse_qs(urlparse(auth_url).query)["state"][0], binding


def _token() -> dict[str, object]:
    return {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600}


@pytest.mark.django_db(transaction=True)
def test_callback_exchanges_the_code_outside_any_transaction(
    context,
    monkeypatch,
):
    user, _, service, _, _, _ = context
    state, binding = _start(context, monkeypatch)
    seen: list[bool] = []

    def post_token(*args, **kwargs):
        seen.append(connection.in_atomic_block)
        return _token()

    monkeypatch.setattr(tokens, "post_token", post_token)

    credential_id = CredentialOAuthSvc().complete_authorization(
        raw_state=state, binding=binding, code="code"
    )

    assert seen == [False]
    stored = Credential.objects.get(pk=credential_id)
    assert json.loads(decrypt_value(stored.encrypted_value))["access_token"] == "a1"
    assert stored.user_id == user.id
    assert stored.service_id == service.id


@pytest.mark.django_db(transaction=True)
def test_callback_revalidates_after_the_exchange(context, monkeypatch):
    user, org, _, _, _, _ = context
    state, binding = _start(context, monkeypatch)

    def post_token(*args, **kwargs):
        # The member leaves while the token endpoint answers.
        Membership.objects.filter(user=user, organization=org).delete()
        return _token()

    monkeypatch.setattr(tokens, "post_token", post_token)

    with pytest.raises(Exception, match="changed"):
        CredentialOAuthSvc().complete_authorization(
            raw_state=state, binding=binding, code="code"
        )
    assert not Credential.objects.filter(user=user).exists()


@pytest.mark.django_db
def test_starting_a_flow_purges_expired_and_consumed_states(
    context,
    monkeypatch,
):
    user, org, service, _, server, _ = context
    registration = create_registration(server)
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
    assert pending.id in remaining
    assert len(remaining) == 2
    assert expired.id not in remaining
    assert consumed.id not in remaining
