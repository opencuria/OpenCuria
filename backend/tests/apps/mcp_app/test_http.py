"""The public MCP endpoint over HTTP: guards first, then the MCP server."""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from asgiref.sync import sync_to_async
from django.core.cache import cache
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from apps.accounts.models import APIKey
from apps.accounts.services.api_keys import APIKeyService
from apps.mcp_app import http as mcp_http
from apps.mcp_app.http import PublicMcpEndpoint, authenticate, origin_allowed
from apps.oauth_server.services.tokens import TokenService
from tests.apps.oauth_server.factories import approved_code, document_client

from .conftest import World, add_organization, text_of

PUBLIC_URL = "https://opencuria.example.com"
MCP_URL = f"{PUBLIC_URL}/api/v1/mcp"
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(autouse=True)
def public_origin(settings) -> None:
    settings.PUBLIC_URL = PUBLIC_URL
    settings.ALLOWED_HOSTS = ["opencuria.example.com"]
    settings.CSRF_TRUSTED_ORIGINS = [PUBLIC_URL]
    cache.clear()


@asynccontextmanager
async def serving() -> AsyncGenerator[PublicMcpEndpoint]:
    """Run the endpoint inside the test's task (anyio task groups need that)."""
    served = PublicMcpEndpoint()
    async with served.running():
        yield served


def _asgi(endpoint: PublicMcpEndpoint) -> Callable[..., Awaitable[None]]:
    """The endpoint as httpx's ASGI transport types apps (plain dicts)."""
    return endpoint.__call__


def _client(endpoint: PublicMcpEndpoint, **headers: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_asgi(endpoint)),
        base_url=PUBLIC_URL,
        headers=headers,
        timeout=30,
    )


async def _api_key(world: World, permissions: list[str] | None) -> str:
    _key, raw = await sync_to_async(APIKeyService().create_key)(
        user=world.user, name="Claude Code", expires_at=None, permissions=permissions
    )
    return raw


async def _post_to(
    endpoint: PublicMcpEndpoint, body: Any, **headers: str
) -> httpx.Response:
    async with _client(endpoint, **ACCEPT, **headers) as client:
        return await client.post("/api/v1/mcp", json=body)


async def _post(body: Any, **headers: str) -> httpx.Response:
    """POST *body* to a running endpoint, as one stateless request."""
    async with serving() as endpoint:
        return await _post_to(endpoint, body, **headers)


async def test_requests_without_credentials_start_the_sign_in(world: World) -> None:
    response = await _post(LIST_TOOLS)

    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith('Bearer error="invalid_token"')
    assert (
        f'resource_metadata="{PUBLIC_URL}/.well-known/oauth-protected-resource'
        '/api/v1/mcp"'
    ) in challenge
    assert 'scope="mcp"' in challenge
    assert response.json()["error"] == "invalid_token"


async def test_api_keys_need_the_mcp_permission(world: World) -> None:
    allowed = await _api_key(world, ["mcp"])
    reading = await _api_key(world, ["workspaces:read"])

    listed = await _post(LIST_TOOLS, Authorization=f"Bearer {allowed}")
    by_header = await _post(LIST_TOOLS, **{"X-API-Key": allowed})
    forbidden = await _post(LIST_TOOLS, Authorization=f"Bearer {reading}")
    unknown = await _post(LIST_TOOLS, Authorization="Bearer kai_unknown")

    assert listed.status_code == by_header.status_code == 200
    names = [tool["name"] for tool in listed.json()["result"]["tools"]]
    assert "workspace_list" in names
    assert forbidden.status_code == 403
    assert "www-authenticate" not in forbidden.headers
    assert forbidden.json()["error"] == "insufficient_scope"
    assert unknown.status_code == 401


async def test_existing_keys_never_get_the_mcp_permission(world: World) -> None:
    raw = await _api_key(world, ["workspaces:read", "harness:run"])
    assert isinstance(
        await sync_to_async(authenticate)(f"Bearer {raw}", None), mcp_http.Refusal
    )
    key = await APIKey.objects.aget(user=world.user)
    assert "mcp" not in key.permissions


async def test_oauth_access_tokens_sign_in_until_revoked(world: World) -> None:
    def connect() -> tuple[str, Any]:
        client = document_client()
        code, pair = approved_code(world.user, client)
        tokens = TokenService().exchange_code(
            {
                "client_id": client.client_id,
                "code": code,
                "code_verifier": pair.verifier,
            }
        )
        return tokens.access_token, client

    token, _client_record = await sync_to_async(connect)()

    signed_in = await _post(LIST_TOOLS, Authorization=f"Bearer {token}")
    await sync_to_async(TokenService().revoke)(
        {
            "token": token,
            "client_id": "https://claude.ai/oauth/claude-code-client-metadata",
        }
    )
    revoked = await _post(LIST_TOOLS, Authorization=f"Bearer {token}")

    assert signed_in.status_code == 200
    assert revoked.status_code == 401
    assert "revoked" in revoked.headers["www-authenticate"]


async def test_hosts_and_browser_origins_are_checked(world: World) -> None:
    key = await _api_key(world, ["mcp"])
    auth = {"Authorization": f"Bearer {key}"}

    foreign_origin = await _post(LIST_TOOLS, Origin="https://evil.example", **auth)
    own_origin = await _post(LIST_TOOLS, Origin=PUBLIC_URL, **auth)
    async with (
        serving() as endpoint,
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_asgi(endpoint)),
            base_url="http://attacker.test",
            headers={**ACCEPT, **auth},
        ) as client,
    ):
        foreign_host = await client.post("/api/v1/mcp", json=LIST_TOOLS)

    assert foreign_origin.status_code == 403
    assert own_origin.status_code == 200
    assert foreign_host.status_code == 400
    assert origin_allowed("HTTPS://OpenCuria.Example.com")
    assert not mcp_http.host_allowed(None)


async def test_each_user_is_rate_limited(world: World, monkeypatch) -> None:
    monkeypatch.setattr(mcp_http, "RATE_LIMIT", 2)
    key = await _api_key(world, ["mcp"])

    answers = [await _post(LIST_TOOLS, Authorization=f"Bearer {key}") for _ in range(3)]

    assert [answer.status_code for answer in answers] == [200, 200, 429]
    assert answers[-1].headers["retry-after"] == "60"


async def test_the_endpoint_answers_503_until_it_runs(world: World) -> None:
    idle = PublicMcpEndpoint()

    response = await _post_to(idle, LIST_TOOLS)

    assert response.status_code == 503


async def test_websockets_are_refused() -> None:
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await _asgi(PublicMcpEndpoint())(
        {"type": "websocket", "path": "/api/v1/mcp"}, receive, send
    )

    assert sent == [{"type": "websocket.close", "code": 1008, "reason": ""}]


async def test_the_mcp_sdk_client_works_across_organizations(world: World) -> None:
    """Claude Code with an API key: tools, a merged list, a call by name."""
    acme = await sync_to_async(add_organization)(
        world, name="Acme", workspace="acme-api"
    )
    key = await _api_key(world, ["mcp"])

    async with (
        serving() as endpoint,
        _client(endpoint, Authorization=f"Bearer {key}") as http_client,
        streamable_http_client(MCP_URL, http_client=http_client) as (read, write, _),
        ClientSession(read, write) as session,
    ):
        init = await session.initialize()
        tools = await session.list_tools()
        listed = await session.call_tool("workspace_list", {})
        got = await session.call_tool("workspace_get", {"workspace": "acme-api"})

    assert init.serverInfo.name == "opencuria"
    assert "organization" in (init.instructions or "")
    assert len(tools.tools) == 31
    assert all("organization" in tool.inputSchema["properties"] for tool in tools.tools)
    assert listed.structuredContent is not None
    assert sorted(
        (w["name"], w["organization"]["name"])
        for w in listed.structuredContent["workspaces"]
    ) == [("acme-api", "Acme"), ("billing-api", "MCP Org")]
    assert got.structuredContent is not None
    assert got.structuredContent["workspace_id"] == str(acme.workspace.id)
    assert json.loads(text_of(got))["name"] == "acme-api"


def test_a_rate_window_evicted_meanwhile_starts_again(monkeypatch) -> None:
    def evicted(_key: str) -> int:
        raise ValueError("Key not found")

    monkeypatch.setattr(mcp_http.cache, "incr", evicted)

    assert mcp_http.within_rate(7, 1) is True
