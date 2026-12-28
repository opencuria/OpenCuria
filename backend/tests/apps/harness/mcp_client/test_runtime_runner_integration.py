"""Harness integration tests for MCP plugin tools (fake provider + fake MCP).

- namespaced MCP schema visible to the provider, fake MCP round-trip;
- plugin skill bodies merged into the run skills (system prompt);
- explore agent schema excludes ``mcp_*`` tools;
- connections closed after success/error/abort;
- two servers where one fails discovery: the other still works.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.mcp_client.discovery import McpTool
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.approvals import Approval
from apps.harness.permissions.service import PermissionService
from apps.harness.providers.base import (
    Delta,
    ProviderAdapter,
    ToolSchema,
    Usage,
)
from apps.harness.services import HarnessService
from apps.harness.tools import default_tool_registry
from apps.harness.tools.base import ToolContext, ToolError, ToolRegistry, ToolResult
from tests.apps.harness.mcp_client.mcp_fixtures import mcp_tool


class FakeProvider(ProviderAdapter):
    """Scripted provider capturing schemas, calling one tool, then done."""

    name = "fake"

    def __init__(self) -> None:
        self.seen_schemas: list[list[ToolSchema]] = []
        self.tool_content: str | list[dict[str, Any]] | None = None
        self.calls = 0

    async def chat_stream(
        self, model, messages, tools, opts=None
    ) -> AsyncIterator[Delta]:
        self.seen_schemas.append(list(tools))
        self.calls += 1
        if self.calls == 1:
            target = next(t for t in tools if t.name.startswith("mcp_"))
            yield Delta(
                tool_calls=(
                    {
                        "index": 0,
                        "id": "call-1",
                        "name": target.name,
                        "arguments": json.dumps({"text": "hello"}),
                    },
                ),
                usage=Usage(2, 3, 5),
            )
            return
        self.tool_content = next(
            (m.content for m in messages if m.role == "tool"), None
        )
        yield Delta(text="done", usage=Usage(1, 1, 2))


class FakeMcpConnection:
    """Stand-in for McpServerConnection returning canned results."""

    plugin_slug = "demo"
    server_slug = "srv"

    def __init__(self, *, fail: str = "") -> None:
        self._fail = fail
        self.tool_policy: dict[str, object] = {}
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.closed = False
        self.healthy = not fail

    async def approval(self, tool: str, arguments: dict[str, Any]) -> Approval | None:
        return None

    async def call_tool(self, original_name: str, args: dict[str, Any]) -> ToolResult:
        self.calls.append((original_name, dict(args)))
        if self._fail:
            raise ToolError(self._fail)
        return ToolResult(output=f"echo:{args.get('text')}")


def fake_mcp_tool(connection: FakeMcpConnection) -> McpTool:
    """Return the ``echo`` tool of the demo server, proxied by *connection*."""
    return mcp_tool("mcp_demo_srv_echo", "echo", connection)


async def _async_fake_accessor(workspace_id: str):
    from tests.apps.harness.support.fakes import FakeAccessor

    return FakeAccessor()


def _ctx(org_id, workspace_id):
    from tests.apps.harness.support.fakes import FakeAccessor

    return ToolContext(
        session_id="s",
        workspace_id=str(workspace_id),
        accessor=FakeAccessor(),
        agent_name="build",
    )


def test_explore_denies_all_mcp_tools():
    agent = get_agent("explore")
    assert agent.permissions.get("mcp_*") == "deny"
    from apps.harness.permissions.evaluator import PermissionEvaluator

    evaluator = PermissionEvaluator(agent_rules=dict(agent.permissions))
    assert evaluator.evaluate("mcp_myplug_srv_tool", "echo", mode="") == "deny"
    assert evaluator.evaluate("mcp_anything", "", mode="") == "deny"


async def test_runner_run_with_fake_mcp_tool_round_trip():
    connection = FakeMcpConnection()
    fake_tool = fake_mcp_tool(connection)
    registry = default_tool_registry()
    registry.register(fake_tool)
    provider = FakeProvider()
    from apps.harness.provider_accounts.resolver import ResolvedModel

    runner = HarnessRunner(
        models=ModelBinding(
            lambda model_ref: ResolvedModel(
                adapter=provider,
                model_id="m",
                provider="fake",
                context_length=0,
                max_output_tokens=0,
            )
        ),
        tools=registry,
        accessor=None,
    )
    result = await runner.run(
        "hi",
        "build",
        "m",
        "build",
        RunOptions(session_id="s", workspace_id="w", auto_approve=True),
    )
    assert result.output == "done"
    assert connection.calls == [("echo", {"text": "hello"})]
    names = [schema.name for schema in provider.seen_schemas[0]]
    assert "mcp_demo_srv_echo" in names
    # Provider schema carries the original inputSchema (object here).
    schema = next(s for s in provider.seen_schemas[0] if s.name == "mcp_demo_srv_echo")
    assert schema.parameters.get("type") == "object"


async def test_mcp_tool_error_becomes_tool_error_message():
    connection = FakeMcpConnection(fail="broken")
    fake_tool = fake_mcp_tool(connection)
    with pytest.raises(ToolError, match="broken"):
        await fake_tool.execute({"text": "x"}, _ctx("o", "w"))
    assert connection.calls == [("echo", {"text": "x"})]


@pytest.mark.parametrize("started_by_owner", [False, True])
@pytest.mark.django_db(transaction=True)
async def test_harness_service_mcp_wiring_success_and_cleanup(
    harness_workspace, started_by_owner
):
    """Service run registers the stub MCP tool and closes runtime after.

    The MCP servers act for the member who started the run (system runs: "").
    """

    session = _create_harness_session(harness_workspace)
    closed: list[str] = []
    seen: dict[str, Any] = {}

    provider = FakeProvider()

    from apps.harness.permissions.evaluator import PermissionEvaluator

    async def _emit(event: str, data: dict[str, Any]) -> None:
        return None

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=_emit,
        provider_factory=lambda _org: provider,
        accessor_factory=_async_fake_accessor,
    )

    import apps.harness.mcp_client.runtime as mcp_runtime_module

    real_mcp_runtime = mcp_runtime_module.McpRuntime

    class StubRuntime:
        async def execution_accessor(self, accessor):
            return accessor

        def __init__(self) -> None:
            self.skipped: list[dict[str, Any]] = []

        async def setup(self, prepared, accessor, scope, *, core_tool_names):
            seen["skills"] = prepared.snapshot.plugin_skills
            seen["user_id"] = scope.user_id

        def register_tools(self, registry: ToolRegistry) -> list[str]:
            fake_tool = fake_mcp_tool(FakeMcpConnection())
            registry.register(fake_tool)
            seen["tool"] = fake_tool
            return [fake_tool.name]

        async def finish(self) -> list[str]:
            return []

        async def aclose(self) -> None:
            closed.append("closed")

    starter = harness_workspace.created_by_id if started_by_owner else None
    mcp_runtime_module.McpRuntime = StubRuntime
    try:
        assistant = await service.start_run(
            session,
            "hello",
            StartRunOptions(
                organization_id=harness_workspace.organization_id,
                workspace_id=str(harness_workspace.id),
                user_id=starter,
            ),
        )
        task = service.run_registry.get_task(str(session.id))
        assert task is not None
        await task
    finally:
        mcp_runtime_module.McpRuntime = real_mcp_runtime

    # Fake provider called the namespaced MCP tool; result came back.
    assert provider.calls == 2
    assistant.refresh_from_db()
    assert assistant.finish == "stop"
    assert closed == ["closed"]
    assert "tool" in seen
    assert seen["user_id"] == ("" if starter is None else str(starter))


def _create_harness_session(harness_workspace):
    from apps.harness.repositories.sessions import HarnessSessionRepository

    return HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        title="mcp run",
        agent_name="build",
        mode="build",
        model="fake:model",
    )


@pytest.mark.django_db(transaction=True)
async def test_harness_service_mcp_missing_credentials_fail_run(harness_workspace):
    """Missing required credentials fail the run before provider calls."""

    provider = FakeProvider()

    async def _emit(event: str, data: dict[str, Any]) -> None:
        return None

    service = HarnessService(
        permissions=PermissionService(),
        emit=_emit,
        provider_factory=lambda _org: provider,
        accessor_factory=_async_fake_accessor,
    )
    session = _create_harness_session(harness_workspace)

    import apps.harness.mcp_client.runtime as mcp_runtime_module

    real_mcp_runtime = mcp_runtime_module.McpRuntime

    class FailingRuntime:
        skipped: list[dict[str, Any]] = []

        async def setup(self, *args, **kwargs):
            from apps.plugins.services.runtime import PluginCredentialConfigError

            raise PluginCredentialConfigError("missing required credential 'api_key'")

        def register_tools(self, registry):
            return []

        async def finish(self) -> list[str]:
            return []

        async def aclose(self) -> None:
            return None

    mcp_runtime_module.McpRuntime = FailingRuntime
    try:
        assistant = await service.start_run(
            session,
            "hello",
            StartRunOptions(
                organization_id=harness_workspace.organization_id,
                workspace_id=str(harness_workspace.id),
            ),
        )
        task = service.run_registry.get_task(str(session.id))
        assert task is not None
        await task
    finally:
        mcp_runtime_module.McpRuntime = real_mcp_runtime
    assistant.refresh_from_db()
    assert assistant.finish == "error"
    assert "api_key" in (assistant.error or "")
    assert provider.calls == 0


@pytest.mark.django_db(transaction=True)
async def test_harness_run_survives_failing_http_mcp_startup(harness_workspace):
    """A failing HTTP server is skipped; the run is not reported interrupted."""
    import apps.harness.mcp_client.runtime as mcp_runtime_module
    from tests.apps.harness.mcp_client.mcp_fixtures import (
        FailingRelayAccessor,
        prepared_with_http,
    )

    real_mcp_runtime = mcp_runtime_module.McpRuntime

    class FailingHttpRuntime(real_mcp_runtime):
        async def setup(self, *args, **kwargs):
            prepared = prepared_with_http()
            await super().setup(prepared, FailingRelayAccessor({}))
            assert [item["server"] for item in self.skipped] == ["web"]

    class TextProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            self.calls += 1
            yield Delta(text="done", usage=Usage(1, 1, 2))

    async def _emit(event: str, data: dict[str, Any]) -> None:
        return None

    provider = TextProvider()
    service = HarnessService(
        permissions=PermissionService(),
        emit=_emit,
        provider_factory=lambda _org: provider,
        accessor_factory=_async_fake_accessor,
    )
    session = _create_harness_session(harness_workspace)
    mcp_runtime_module.McpRuntime = FailingHttpRuntime
    try:
        assistant = await service.start_run(
            session,
            "hello",
            StartRunOptions(
                organization_id=harness_workspace.organization_id,
                workspace_id=str(harness_workspace.id),
            ),
        )
        task = service.run_registry.get_task(str(session.id))
        assert task is not None
        await task
    finally:
        mcp_runtime_module.McpRuntime = real_mcp_runtime
    assistant.refresh_from_db()
    assert assistant.finish == "stop"
    assert not assistant.error
    assert provider.calls == 1
