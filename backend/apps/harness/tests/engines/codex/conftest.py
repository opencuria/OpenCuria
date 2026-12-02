"""Fixtures for Codex engine tests that need a configured workspace and account."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
from aiohttp import web

from apps.harness import tools as harness_tools
from apps.harness.provider_accounts.catalog import clear_models_cache
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.models_catalog import (
    normalize_openrouter_catalog,
)
from apps.harness.services import HarnessService
from apps.harness.tests.engines.codex.service_support import Responses, ServiceAccessor
from apps.harness.tests.engines.codex.support import PINNED, McpWriteTool
from apps.plugins.services.runtime_snapshot import (
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)


@pytest.fixture
def codex_setup(harness_workspace):
    workspace = harness_workspace
    owner = workspace.created_by
    org = workspace.runner.organization_id
    accounts = ProviderAccountService()
    account = accounts.save_account(
        organization_id=org,
        user=owner,
        provider="chatgpt",
        payload={
            "label": "Subscription",
            "access": "access-secret",
            "refresh": "refresh-secret",
            "account_id": "chatgpt-account",
            "expires": int(time.time() * 1000) + 3600_000,
        },
    )
    service = HarnessService()
    service.conversation_events.emit_sync = lambda *_: None
    clear_models_cache()
    return SimpleNamespace(
        workspace=workspace,
        org=org,
        owner=owner,
        account=account,
        accounts=accounts,
        service=service,
    )


@pytest.fixture
async def runtime(harness_workspace, tmp_path, monkeypatch):
    if not PINNED.exists():
        pytest.skip("Pinned Codex binary unavailable; set OPENCURIA_TEST_CODEX_BINARY")
    provider = Responses()
    app = web.Application()
    app.router.add_post("/v1/responses", provider.handle)
    app.router.add_post("/v1/chat/completions", provider.handle_chat_completions)

    async def models(_):
        return web.json_response({"data": []})

    app.router.add_get("/v1/models", models)
    server = web.AppRunner(app)
    await server.setup()
    site = web.TCPSite(server, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    accessor = ServiceAccessor(tmp_path / "workspace")
    events = []

    async def emit(name, data):
        events.append((name, data))

    async def access(_):
        return accessor

    service = HarnessService(emit=emit, accessor_factory=access)
    provider.observe = lambda: {
        key: {
            "account_ids": dict(ctx.get("account_ids") or {}),
            "provider_turn_id": str(ctx.get("provider_turn_id")),
        }
        for key, run in service.run_registry.records.items()
        if (ctx := run.context) is not None
    }
    service.conversation_events.emit_sync = lambda *_: None
    original_tools = harness_tools.default_tool_registry

    def registered_mcp_tools(*args, **kwargs):
        registry = original_tools(*args, **kwargs)
        registry.register(McpWriteTool())
        return registry

    monkeypatch.setattr(harness_tools, "default_tool_registry", registered_mcp_tools)
    # Empty, already-resolved plugin snapshot; real McpRuntime still executes.
    service.plugin_runtime.prepare = lambda *_: PreparedPluginRuntime(
        snapshot=WorkspacePluginSnapshot(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            plugins=(),
        ),
        plaintexts={},
    )
    catalog = normalize_openrouter_catalog(
        {
            "data": [
                {
                    "id": "acme/local",
                    "name": "Local",
                    "context_length": 32000,
                    "supported_parameters": ["tools", "reasoning"],
                    "reasoning": {
                        "supported_efforts": ["low", "high"],
                        "default_effort": "low",
                    },
                }
            ]
        }
    )
    monkeypatch.setattr(
        "apps.harness.providers.models_catalog.fetch_openrouter_models",
        lambda **_: catalog,
    )
    clear_models_cache()
    # The loopback provider stands in for an operator-allowed private host.
    monkeypatch.setattr(
        "django.conf.settings.PROVIDER_PRIVATE_HOSTS", ["127.0.0.1"], raising=False
    )
    accounts = ProviderAccountService()
    account = accounts.save_account(
        organization_id=harness_workspace.runner.organization_id,
        user=harness_workspace.created_by,
        provider="openrouter",
        payload={
            "label": "Loopback",
            "api_key": "local-secret-key",
            "base_url": f"http://127.0.0.1:{port}/v1",
        },
    )
    data = SimpleNamespace(
        service=service,
        accessor=accessor,
        provider=provider,
        events=events,
        accounts=accounts,
        account=account,
        workspace=harness_workspace,
    )
    try:
        yield data
    finally:
        provider.release.set()
        provider.title_release.set()
        tasks = [
            run.task
            for run in service.run_registry.records.values()
            if run.task is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for stream in accessor.streams:
            if stream.process.returncode is None:
                await stream.aclose()
        await server.cleanup()
        clear_models_cache()
