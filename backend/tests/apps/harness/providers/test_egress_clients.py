"""The provider HTTP clients: pinned, no redirects, no environment, own timeout."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from typing_extensions import override

from apps.harness.providers import egress
from apps.harness.providers.egress import (
    PUBLIC_CLIENT_TIMEOUT_SECONDS,
    ProviderEndpointError,
    pinned_client,
    provider_client,
    provider_sync_client,
    public_client,
)
from common import public_egress

HOST = "models.internal"
ESCAPED = r"^Connection escaped its pinned host$"


class _RedirectServer:
    """Answers every GET with a redirect to /moved and records the paths."""

    def __init__(self) -> None:
        self.paths: list[str] = []
        paths = self.paths

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/moved")
                self.send_header("Content-Length", "0")
                self.end_headers()

            @override
            def log_message(self, format: str, *args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://{HOST}:{self.port}/v1"


@pytest.fixture
def redirects() -> Iterator[_RedirectServer]:
    server = _RedirectServer()
    thread = threading.Thread(target=server.server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.server.shutdown()
    thread.join(timeout=2)
    server.server.server_close()


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Answer DNS from a table; the socket module also connects through it.

    An address answers itself, as the system resolver does.
    """
    table: dict[str, str] = {}

    def getaddrinfo(host: str, port: object, *_args: object, **_kwargs: object):
        address = host if host.replace(".", "").isdigit() else table.get(host)
        if address is None:
            raise OSError("unknown host")
        return [(2, 1, 6, "", (address, port))]

    monkeypatch.setattr(public_egress.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(egress.socket, "getaddrinfo", getaddrinfo)
    return table


@pytest.fixture
def proxied_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point every proxy variable at a port where nothing listens."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
        monkeypatch.setenv(name.lower(), "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)


@pytest.mark.usefixtures("proxied_environment")
async def test_the_async_client_returns_a_redirect_instead_of_following_it(
    dns: dict[str, str], redirects: _RedirectServer
) -> None:
    dns[HOST] = "127.0.0.1"

    async with provider_client(
        redirects.base_url,
        provider="local",
        http_timeout=7.5,
        private_hosts=[HOST.upper()],
    ) as client:
        response = await client.get(f"{redirects.base_url}/models")
        with pytest.raises(httpx.ConnectError, match=ESCAPED):
            await client.get(f"http://other.internal:{redirects.port}/")

    assert (response.status_code, response.headers["location"]) == (302, "/moved")
    assert redirects.paths == ["/v1/models"]
    assert client.timeout == httpx.Timeout(7.5)
    assert client.trust_env is False


@pytest.mark.usefixtures("proxied_environment")
def test_the_sync_client_returns_a_redirect_instead_of_following_it(
    dns: dict[str, str], redirects: _RedirectServer
) -> None:
    dns[HOST] = "127.0.0.1"

    with provider_sync_client(
        redirects.base_url,
        provider="local",
        http_timeout=7.5,
        private_hosts=[HOST.upper()],
    ) as client:
        response = client.get(f"{redirects.base_url}/models")
        with pytest.raises(httpx.ConnectError, match=ESCAPED):
            client.get(f"http://other.internal:{redirects.port}/")

    assert (response.status_code, response.headers["location"]) == (302, "/moved")
    assert redirects.paths == ["/v1/models"]
    assert client.timeout == httpx.Timeout(7.5)
    assert client.trust_env is False


async def test_a_pinned_client_reaches_only_its_host(
    redirects: _RedirectServer,
) -> None:
    async with pinned_client(HOST, ("127.0.0.1",), http_timeout=3.0) as client:
        response = await client.get(f"{redirects.base_url}/models")
        with pytest.raises(httpx.ConnectError, match=ESCAPED):
            await client.get(f"http://other.internal:{redirects.port}/")

    assert response.status_code == 302
    assert redirects.paths == ["/v1/models"]
    assert client.timeout == httpx.Timeout(3.0)
    assert client.trust_env is False


async def test_a_pinned_client_uses_a_given_transport() -> None:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(204)

    transport = httpx.MockTransport(handle)
    async with pinned_client(
        HOST, ("127.0.0.1",), http_timeout=3.0, transport=transport
    ) as client:
        response = await client.get(f"https://{HOST}/v1/models")

    assert response.status_code == 204
    assert seen == [f"https://{HOST}/v1/models"]


@pytest.mark.usefixtures("dns")
async def test_given_clients_are_used_as_they_are_without_resolving() -> None:
    url = "https://unknown.example/v1"
    async with (
        httpx.AsyncClient() as given,
        provider_client(url, provider="p", http_timeout=1.0, client=given) as client,
        public_client(client=given) as public,
    ):
        assert client is given
        assert public is given
    with (
        httpx.Client() as given_sync,
        provider_sync_client(
            url, provider="p", http_timeout=1.0, client=given_sync
        ) as sync_client,
    ):
        assert sync_client is given_sync


async def _open_async(url: str) -> None:
    async with provider_client(url, provider="acme", http_timeout=1.0):
        pass


def _open_sync(url: str) -> None:
    with provider_sync_client(url, provider="acme", http_timeout=1.0):
        pass


@pytest.mark.usefixtures("dns")
async def test_unreachable_endpoints_name_their_provider() -> None:
    url = "https://unknown.example/v1"
    message = r"^Provider endpoint is not reachable: Host 'unknown.example' could"

    with pytest.raises(ProviderEndpointError, match=message) as raised:
        await _open_async(url)
    assert raised.value.provider == "acme"
    with pytest.raises(ProviderEndpointError, match=message) as raised_sync:
        _open_sync(url)
    assert raised_sync.value.provider == "acme"


async def test_the_public_client_has_httpx_s_timeout_unless_given_one() -> None:
    async with public_client() as client:
        assert client.timeout == httpx.Timeout(PUBLIC_CLIENT_TIMEOUT_SECONDS)
    async with public_client(http_timeout=2.5) as client:
        assert client.timeout == httpx.Timeout(2.5)
    assert client.is_closed
