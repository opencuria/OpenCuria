"""The MCP OAuth endpoint guard: HTTPS syntax, ports, public addresses, deadlines."""

from __future__ import annotations

import json
import ssl
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from apps.credentials.exceptions import OAuthError
from apps.credentials.oauth import transport
from common.public_egress import NonPublicAddressError, UnresolvableHostError
from tests.support.rendered_logs import rendered_logs

PUBLIC = ("93.184.216.34",)
INVALID = r"^OAuth endpoint URL is invalid$"
NOT_HTTPS = r"^OAuth endpoints must be valid HTTPS URLs$"


@pytest.fixture
def resolved(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Record the (host, port) pairs the guard resolves; every one is public."""
    calls: list[tuple[str, int]] = []

    def resolve(host: str, port: int) -> tuple[str, ...]:
        calls.append((host, port))
        return PUBLIC

    monkeypatch.setattr(transport, "resolve_public_addresses", resolve)
    return calls


@pytest.mark.parametrize(
    ("url", "host", "port"),
    [
        ("https://auth.example/token", "auth.example", 443),
        ("https://Auth.Example:1/token", "auth.example", 1),
        ("https://auth.example:65535/a!b", "auth.example", 65535),
        ("https://auth.example/token?audience=mcp", "auth.example", 443),
    ],
)
def test_https_endpoints_resolve_their_host_and_port(
    resolved: list[tuple[str, int]], url: str, host: str, port: int
) -> None:
    assert transport.validate_endpoint(url) == (url, PUBLIC)
    assert resolved == [(host, port)]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("", INVALID),
        ("https://auth.example/a b", INVALID),
        ("https://auth.example/\ttoken", INVALID),
        ("https://auth.example:0/token", INVALID),
        ("https://auth.example:65536/token", INVALID),
        ("https://auth.example:port/token", INVALID),
        ("http://auth.example/token", NOT_HTTPS),
        ("https:///token", NOT_HTTPS),
        ("https://user@auth.example/token", NOT_HTTPS),
        ("https://:secret@auth.example/token", NOT_HTTPS),
        ("https://@auth.example/token", NOT_HTTPS),
        ("https://auth.example/token#fragment", NOT_HTTPS),
    ],
)
def test_malformed_endpoints_never_resolve(
    resolved: list[tuple[str, int]], url: str, message: str
) -> None:
    with pytest.raises(OAuthError, match=message):
        transport.validate_endpoint(url)
    assert resolved == []


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.example/mcp?",
        "https://mcp.example/mcp?tenant=a",
        "https://mcp.example/mcp#",
    ],
)
def test_mcp_server_urls_carry_no_query_or_fragment_marker(
    resolved: list[tuple[str, int]], url: str
) -> None:
    with pytest.raises(OAuthError, match=NOT_HTTPS):
        transport.validate_endpoint(url, oauth_server_url=True)
    assert resolved == []


def test_a_plain_mcp_server_url_passes(resolved: list[tuple[str, int]]) -> None:
    url = "https://mcp.example/mcp"

    assert transport.validate_endpoint(url, oauth_server_url=True) == (url, PUBLIC)
    assert resolved == [("mcp.example", 443)]


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (
            NonPublicAddressError("10.0.0.1"),
            r"^OAuth endpoints cannot target private or local addresses$",
        ),
        (UnresolvableHostError("nx"), r"^OAuth endpoint host could not be resolved$"),
    ],
)
def test_resolver_failures_become_one_message_without_their_cause(
    monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
) -> None:
    def fail(host: str, port: int) -> tuple[str, ...]:
        raise error

    monkeypatch.setattr(transport, "resolve_public_addresses", fail)

    with pytest.raises(OAuthError, match=message) as raised:
        transport.validate_endpoint("https://auth.example/token")
    assert raised.value.__suppress_context__


def test_a_flow_inside_a_flow_keeps_the_earlier_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock[0])

    with transport.flow_deadline(5.0):
        with transport.flow_deadline(60.0):
            assert transport._request_deadline() == 105.0
        with transport.flow_deadline(2.0):
            assert transport._request_deadline() == 102.0
        clock[0] = 105.0
        with pytest.raises(OAuthError, match=r"^OAuth endpoint request timed out$"):
            transport._request_deadline()
    assert transport._request_deadline() == 105.0 + transport.REQUEST_SECONDS


@pytest.fixture
def boundary(
    monkeypatch: pytest.MonkeyPatch, resolved: list[tuple[str, int]]
) -> MagicMock:
    """Record what the request hands the pinned transport and the network."""
    handler = MagicMock(return_value=httpx.Response(200, json={"ok": True}))
    pinned = MagicMock(return_value=httpx.MockTransport(handler))
    monkeypatch.setattr(transport, "pinned_transport", pinned)
    handler.pinned = pinned
    return handler


def test_requests_pin_the_checked_addresses_with_verified_tls(
    boundary: MagicMock,
) -> None:
    status, _, body = transport.request(
        "POST", "https://auth.example/register", json_body={"client_name": "x"}
    )

    assert (status, body) == (200, {"ok": True})
    (host, addresses), options = boundary.pinned.call_args
    assert (host, addresses) == ("auth.example", PUBLIC)
    context = options["ssl_context"]
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    request: httpx.Request = boundary.call_args.args[0]
    assert json.loads(request.content) == {"client_name": "x"}
    assert request.headers.get_list("Accept") == ["application/json"]


def test_a_caller_may_name_its_own_accept_header(boundary: MagicMock) -> None:
    headers = {"Accept": "application/x-www-form-urlencoded"}

    transport.request("GET", "https://auth.example/metadata", headers=headers)

    request: httpx.Request = boundary.call_args.args[0]
    assert request.headers.get_list("Accept") == ["application/x-www-form-urlencoded"]


def test_a_large_response_fails_with_its_own_message(boundary: MagicMock) -> None:
    boundary.return_value = httpx.Response(
        200, content=b"x" * (transport.MAX_RESPONSE + 1)
    )

    with pytest.raises(OAuthError, match=r"^OAuth endpoint response is too large$"):
        transport.request("GET", "https://auth.example/metadata")


def test_failures_log_the_host_they_concern(boundary: MagicMock) -> None:
    def fail(request: Any) -> httpx.Response:
        raise httpx.ConnectError("refused")

    boundary.side_effect = fail
    with rendered_logs() as logs, pytest.raises(OAuthError):
        transport.request("GET", "https://auth.example/metadata")

    assert logs.event("mcp_oauth_request_failed")["host"] == "auth.example"
