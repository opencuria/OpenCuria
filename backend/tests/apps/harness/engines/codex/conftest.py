"""Fixtures for Codex engine tests that need a configured workspace and account."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator
from types import SimpleNamespace

import pytest
from aiohttp import web

from apps.harness.provider_accounts.catalog import clear_models_cache
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.services import HarnessService
from tests.apps.harness.engines.codex.chatgpt_fixtures import (
    ACCOUNT,
    ChatGptBackend,
    settings_for,
)
from tests.apps.harness.engines.codex.codex_fixtures import PINNED
from tests.apps.harness.engines.codex.service_fixtures import (
    NoPluginRuntime,
    Responses,
    ServiceAccessor,
    connect_provider,
)


@pytest.fixture
def codex_setup(harness_workspace, monkeypatch):
    workspace = harness_workspace
    owner = workspace.created_by
    org = workspace.organization_id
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
    monkeypatch.setattr(service.conversation_events, "emit_sync", lambda *_: None)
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
    port = server.addresses[0][1]
    accessor = ServiceAccessor(tmp_path / "workspace")
    events = []

    async def emit(name, data):
        events.append((name, data))

    async def access(_):
        return accessor

    service = HarnessService(
        emit=emit, accessor_factory=access, plugin_runtime=NoPluginRuntime()
    )
    provider.observe = lambda: {
        key: {
            "account_ids": dict(ctx.get("account_ids") or {}),
            "provider_turn_id": str(ctx.get("provider_turn_id")),
        }
        for key, run in service.run_registry.records.items()
        if (ctx := run.context) is not None
    }
    monkeypatch.setattr(service.conversation_events, "emit_sync", lambda *_: None)
    accounts, account = connect_provider(harness_workspace, monkeypatch, port)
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


@pytest.fixture
async def chatgpt(runtime, monkeypatch) -> AsyncGenerator[ChatGptBackend]:
    """A connected ChatGPT account whose backend answers what the test says."""
    backend = ChatGptBackend()
    server = web.AppRunner(backend.application())
    await server.setup()
    # One address: each one "localhost" stands for would get a port of its own.
    await web.TCPSite(server, "127.0.0.1", 0).start()
    monkeypatch.setattr(
        "apps.harness.engines.codex.engine.runtime_settings",
        settings_for(server.addresses[0][1]),
    )
    runtime.accounts.save_account(
        organization_id=runtime.workspace.organization_id,
        user=runtime.workspace.created_by,
        provider="chatgpt",
        payload={
            "label": "Loopback",
            "access": backend.access,
            "refresh": "refresh-secret",
            "account_id": ACCOUNT,
            "expires": int(time.time() * 1000) + 3600_000,
        },
    )
    try:
        yield backend
    finally:
        await server.cleanup()
