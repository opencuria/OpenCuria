"""The backend's own client for OAuth MCP servers: origin, client options, auth."""

from __future__ import annotations

import httpx
import pytest

from apps.harness.mcp_client import http_messages, public_http
from apps.harness.mcp_client.discovery import McpServerHealthError
from apps.harness.mcp_client.public_http import (
    PublicEndpointError,
    PublicOrigin,
    build_public_http_client,
    oauth_client_factory,
    resolve_public_origin,
)
from common.public_egress import NonPublicAddressError

PUBLIC = ("93.184.216.34",)
ORIGIN = PublicOrigin(host="mcp.example", port=443, addresses=PUBLIC)


@pytest.fixture
def resolved(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    calls: list[tuple[str, int]] = []

    def resolve(host: str, port: int) -> tuple[str, ...]:
        calls.append((host, port))
        return PUBLIC

    monkeypatch.setattr(public_http, "resolve_public_addresses", resolve)
    return calls


async def test_an_https_server_resolves_its_host_and_port_once(
    resolved: list[tuple[str, int]],
) -> None:
    origin = await resolve_public_origin("https://MCP.Example:8443/mcp")

    assert origin == PublicOrigin(host="mcp.example", port=8443, addresses=PUBLIC)
    assert resolved == [("mcp.example", 8443)]


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("not a url", r"^MCP server URL is invalid$"),
        ("http://mcp.example/mcp", r"^OAuth MCP servers must use HTTPS$"),
    ],
)
async def test_a_server_that_is_no_https_url_never_resolves(
    resolved: list[tuple[str, int]], url: str, message: str
) -> None:
    with pytest.raises(PublicEndpointError, match=message) as raised:
        await resolve_public_origin(url)
    assert raised.value.__suppress_context__ or raised.value.__context__ is None
    assert resolved == []


async def test_a_resolver_refusal_keeps_its_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(host: str, port: int) -> tuple[str, ...]:
        raise NonPublicAddressError("mcp.example resolves to a private address")

    monkeypatch.setattr(public_http, "resolve_public_addresses", refuse)

    with pytest.raises(
        PublicEndpointError, match=r"^mcp.example resolves to a private address$"
    ) as raised:
        await resolve_public_origin("https://mcp.example/mcp")
    assert raised.value.__suppress_context__


async def test_clients_follow_no_redirects_and_read_no_environment() -> None:
    timeout = httpx.Timeout(5.0, read=20.0)
    async with (
        build_public_http_client(ORIGIN) as default,
        build_public_http_client(ORIGIN, timeout=timeout) as given,
    ):
        assert default.follow_redirects is False
        assert default.trust_env is False
        assert default.timeout == httpx.Timeout(30.0, read=300.0)
        assert given.timeout == timeout
        assert default.cookies is not given.cookies


async def test_a_server_cannot_send_endless_messages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(http_messages, "MAX_MESSAGE_BYTES", 100)
    answer = httpx.MockTransport(lambda _request: httpx.Response(200, text="[" * 101))
    monkeypatch.setattr(
        public_http, "async_pinned_transport", lambda *_pin, **_options: answer
    )

    async with build_public_http_client(ORIGIN) as client:
        with pytest.raises(httpx.ReadError, match="message is too large"):
            await client.get("https://mcp.example/mcp")


async def test_oauth_clients_carry_the_auth_and_the_given_timeout() -> None:
    auth = httpx.BasicAuth("user", "pass")
    timeout = httpx.Timeout(7.0, read=70.0)
    build = oauth_client_factory(ORIGIN, auth)

    async with build({"X-Trace": "1"}, timeout) as client:
        assert client.auth is auth
        assert client.timeout == timeout
        assert client.headers["X-Trace"] == "1"


@pytest.mark.parametrize("name", ["Authorization", "authorization", "AUTHORIZATION"])
def test_no_header_may_replace_the_oauth_token(name: str) -> None:
    build = oauth_client_factory(ORIGIN, httpx.BasicAuth("user", "pass"))

    with pytest.raises(
        McpServerHealthError, match=r"^OAuth Authorization header cannot be overridden$"
    ):
        build({name: "Bearer other"}, httpx.Timeout(5.0))
