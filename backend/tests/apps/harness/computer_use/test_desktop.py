"""Agent claims against a contract-level runner ledger."""

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.types import CallToolResult

from apps.harness.access.base import RunnerAccessorError
from apps.harness.access.environment import ExecutionEnvironmentAccessor
from apps.harness.computer_use.desktop import AgentDesktop, DesktopBusyError
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.runs.departure import RunRecordings
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.desktop import DesktopTool
from apps.plugins.services.runtime_snapshot import (
    DesktopResourceSnapshot,
    EffectivePluginSnapshot,
    PluginMcpServerSnapshot,
    PluginResourcesSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)
from tests.apps.harness.computer_use.desktop_fixtures import connection
from tests.apps.harness.computer_use.lease_fixtures import DesktopWorld
from tests.support.rendered_logs import SECRET, rendered_logs


async def test_status_distinguishes_other_claim_and_start_always_acquires_own(
    desktop_workspace: DesktopWorld,
):
    world = desktop_workspace
    viewer = {
        "lease_id": "viewer",
        "owner_id": "user",
        "kind": "viewer",
        "epoch": "epoch",
        "revision": 1,
    }
    await world.accessor.desktop_action("hold", viewer)
    first, second = await world.agent(), await world.agent()
    status = await first.action("status")
    assert status == {
        "active": True,
        "own_claim": False,
        "own_claim_state": "reserved",
        "other_claim_count": 1,
        "held_by_others": True,
        "needs_start": True,
        "DISPLAY": ":1",
        "XAUTHORITY": "/root/.Xauthority",
    }
    await asyncio.gather(first.action("start"), second.action("start"))
    assert (await first.action("status"))["other_claim_count"] == 2
    await world.accessor.desktop_action("release", viewer)
    await first.action("stop")
    assert (await second.action("status"))["own_claim"]
    status = await first.action("status")
    assert status["active"]
    assert not status["own_claim"]
    assert status["needs_start"]
    await second.action("stop")
    assert not (await second.action("status"))["active"]


async def test_cua_playwright_and_explicit_action_share_one_claim(
    desktop_workspace: DesktopWorld,
):
    world = desktop_workspace
    desktop = await world.agent()
    cua, playwright = connection(desktop), connection(desktop, "playwright")
    await cua.call_tool("js", {"code": "await cua.getState()"})
    await playwright.call_tool("browser_navigate", {"url": "about:blank"})
    status = await desktop.action("start")
    assert status["own_claim"]
    assert status["other_claim_count"] == 0
    assert len(world.runner.unfinished()) == 1
    meta = cua._request_meta()
    assert meta is not None
    assert meta["opencuria/context"]["display"] == ":1"
    # Stopping does not close connections, and a later operational call reclaims.
    await desktop.action("stop")
    assert not cua._closed
    assert not playwright._closed
    # Desktop stop only cancels the worker's execution; the turn goes on.
    session = cua._session
    assert isinstance(session, AsyncMock)
    session.call_tool.assert_any_await(
        "turn_ended",
        {"session_id": "", "turn_id": "", "hook_event_name": "DesktopStop"},
        meta=cua._request_meta(),
        read_timeout_seconds=timedelta(seconds=5),
    )
    assert not cua._turn_stopped
    await playwright.call_tool("browser_navigate", {"url": "about:blank"})
    assert (await desktop.action("status"))["own_claim"]
    await cua.call_tool("js", {"code": "await cua.getState()"})
    assert not cua._turn_ended


async def test_stop_waits_for_operation_and_blocks_same_agent_parallel_input(
    desktop_workspace: DesktopWorld,
):
    desktop = await desktop_workspace.agent()
    entered, proceed = asyncio.Event(), asyncio.Event()

    async def operation():
        async with desktop.operation(exclusive_input=True):
            entered.set()
            await proceed.wait()

    running = asyncio.create_task(operation())
    await entered.wait()
    stopping = asyncio.create_task(desktop.action("stop"))
    await asyncio.sleep(0)
    assert not stopping.done()
    proceed.set()
    await running
    assert not (await stopping)["active"]
    async with desktop.operation(exclusive_input=True):
        other = await desktop_workspace.agent()
        with pytest.raises(DesktopBusyError, match="busy"):
            async with other.operation(exclusive_input=True):
                pytest.fail("Two agents got input ownership")


async def test_rejected_stop_keeps_the_claim_and_a_retry_releases_it(
    desktop_workspace: DesktopWorld,
):
    world = desktop_workspace
    desktop = await world.agent()
    await desktop.action("start")
    world.runner.fail_next("unhold", "Desktop stop is unconfirmed")
    with pytest.raises(RunnerAccessorError, match="unconfirmed"):
        await desktop.action("stop")
    lease = desktop.lease
    assert lease is not None
    assert lease.held
    assert (await desktop.action("status"))["own_claim"]
    assert not (await desktop.action("stop"))["own_claim"]
    revisions = [args["activation_revision"] for args in world.runner.actions("unhold")]
    assert revisions == [2, 3]


@pytest.mark.parametrize(
    "failure", [TimeoutError(f"no answer {SECRET}"), RunnerAccessorError(SECRET)]
)
async def test_a_finished_run_outlives_a_recording_nobody_can_stop(
    desktop_workspace: DesktopWorld, monkeypatch: pytest.MonkeyPatch, failure: Exception
):
    world = desktop_workspace
    runtime = McpRuntime()
    runtime.desktop = desktop = await world.agent()
    recordings = RunRecordings([], runtime)
    await connection(desktop, recording=True).call_tool("js", {"code": "1"})
    [path] = world.runner.recordings.values()

    async def away(*_args: object) -> dict[str, object]:
        raise failure

    with monkeypatch.context() as restart, rendered_logs() as logs:
        restart.setattr(world.accessor, "desktop_action", away)
        assert await recordings.finish() == []
    logs.assert_secret_safe(
        "desktop_recording_unfinished", error=type(failure).__name__
    )

    # The teardown asks again and still delivers the video.
    assert await recordings.finish() == [path]
    assert world.runner.recordings == {}


async def test_activation_revisions_fence_every_hold_and_unhold(
    desktop_workspace: DesktopWorld,
):
    world = desktop_workspace
    desktop = await world.agent()
    await desktop.action("start")
    await desktop.action("stop")
    await desktop.action("start")
    await desktop.aclose()
    sent = [
        (request["action"], request.get("args", {}).get("activation_revision"))
        for request in world.runner.requests
        if request["action"] in {"hold", "unhold", "release"}
    ]
    assert sent == [("hold", 1), ("unhold", 2), ("hold", 3), ("release", 3)]
    assert not world.runner.unfinished()
    with pytest.raises(RuntimeError, match="closed"):
        await desktop.action("start")


async def test_an_activated_claim_whose_lease_expired_is_not_owned(
    desktop_workspace: DesktopWorld,
):
    world = desktop_workspace
    desktop = await world.agent()
    await desktop.action("start")
    assert desktop.lease is not None
    world.runner.leases[desktop.lease.lease_id].expired = True

    status = await desktop.action("status")

    assert not status["own_claim"]
    assert status["needs_start"]


async def test_display_loss_is_revalidated_and_a_runner_restart_fails_closed(
    desktop_workspace: DesktopWorld,
):
    world = desktop_workspace
    desktop = await world.agent()
    await desktop.action("start")
    world.runner.display_active = False
    assert (await desktop.action("status"))["needs_start"]
    holds = len(world.runner.actions("hold"))
    assert (await desktop.action("start"))["active"]
    assert len(world.runner.actions("hold")) == holds + 1
    world.runner.epoch = "new-epoch"
    with pytest.raises(RuntimeError, match="stale"):
        await desktop.action("status")
    with pytest.raises(RunnerAccessorError, match="Stale runner epoch"):
        await desktop.action("start")


async def test_runtime_shares_binding_and_exposes_backend_tool_only_with_plugin(
    desktop_workspace, monkeypatch
):
    world = desktop_workspace
    opened = []

    async def open_connection(conn, accessor):
        opened.append(conn)
        conn._accessor = accessor
        conn._session = AsyncMock()
        return []

    monkeypatch.setattr(McpServerConnection, "open", open_connection)
    plugins = tuple(
        EffectivePluginSnapshot(
            id=uuid4(),
            name=slug,
            slug=slug,
            description="",
            organization_id=None,
            is_global=True,
            mcp_servers=(
                PluginMcpServerSnapshot(
                    id=uuid4(),
                    name=slug,
                    slug="cua_repl" if slug == "computer-use" else "browser",
                    transport="stdio",
                    command="server",
                    resources=PluginResourcesSnapshot(
                        desktop=DesktopResourceSnapshot(activation="first_tool")
                    ),
                ),
            ),
        )
        for slug in ("computer-use", "playwright")
    )
    prepared = PreparedPluginRuntime(
        WorkspacePluginSnapshot(
            workspace_id=world.workspace,
            organization_id=uuid4(),
            plugins=plugins,
        )
    )
    runtime = McpRuntime()
    try:
        await runtime.setup(prepared=prepared, accessor=world.accessor)
        assert len(opened) == 2
        assert opened[0].desktop_lease is opened[1].desktop_lease
        assert opened[0].agent_desktop is opened[1].agent_desktop
        assert runtime.desktop is not None
        assert not (await runtime.desktop.action("status"))["active"]
        registry = ToolRegistry()
        assert DesktopTool.name in runtime.register_tools(registry)
        assert isinstance(
            await runtime.execution_accessor(world.accessor),
            ExecutionEnvironmentAccessor,
        )
    finally:
        await runtime.aclose()
    assert not world.runner.unfinished()


async def test_cancelled_cua_fences_worker_before_releasing_shared_input(
    desktop_workspace,
):
    desktop = await desktop_workspace.agent()
    cua = connection(desktop)
    entered = asyncio.Event()
    order = []

    async def invoke(name, *args, **kwargs):
        if name == "js":
            entered.set()
            await asyncio.Event().wait()
        order.append("worker_stopped")
        return CallToolResult(content=[])

    session = cua._session
    assert isinstance(session, AsyncMock)
    session.call_tool.side_effect = invoke
    original = desktop.accessor.desktop_action

    async def rpc(action, args=None):
        if action == "input_release":
            order.append("input_released")
        return await original(action, args)

    desktop.accessor.desktop_action = rpc
    task = asyncio.create_task(cua.call_tool("js", {"code": "busy()"}))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert order == ["worker_stopped", "input_released"]


def test_desktop_tool_uses_shared_role_and_permission_gates(fake_accessor):
    from apps.harness.agents.definitions import get_agent
    from apps.harness.permissions.evaluator import PermissionEvaluator
    from apps.harness.tools.invocation import AuthorizedToolDispatcher

    desktop = AgentDesktop(fake_accessor, str(uuid4()))
    registry = ToolRegistry()
    registry.register(DesktopTool(desktop))
    dispatcher = AuthorizedToolDispatcher(
        tools=registry,
        accessor=fake_accessor,
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
    )
    assert (
        dispatcher._decide(get_agent("build"), DesktopTool.name, "desktop", "build")
        == "allow"
    )
    assert (
        dispatcher._decide(get_agent("plan"), DesktopTool.name, "desktop", "plan")
        == "ask"
    )
    assert (
        dispatcher._decide(get_agent("explore"), DesktopTool.name, "desktop", "build")
        == "deny"
    )
    denied = AuthorizedToolDispatcher(
        tools=registry,
        accessor=fake_accessor,
        evaluator=PermissionEvaluator(global_rules={DesktopTool.name: "deny"}),
    )
    assert (
        denied._decide(get_agent("build"), DesktopTool.name, "desktop", "build")
        == "deny"
    )


@pytest.mark.parametrize(("logins", "guest_offers"), [(True, True), (False, False)])
async def test_runtime_offers_browser_login_only_with_attached_logins(
    desktop_workspace, monkeypatch, logins: bool, guest_offers: bool
):
    from apps.harness.mcp_client.runtime import RunScope
    from apps.harness.mcp_client.scopes import ScopedDesktopTool
    from apps.harness.tools.browser_login import BrowserLoginTool

    world = desktop_workspace

    async def open_connection(conn, accessor):
        conn._accessor = accessor
        conn._session = AsyncMock()
        return []

    monkeypatch.setattr(McpServerConnection, "open", open_connection)
    plugin = EffectivePluginSnapshot(
        id=uuid4(),
        name="playwright",
        slug="playwright",
        description="",
        organization_id=None,
        is_global=True,
        mcp_servers=(
            PluginMcpServerSnapshot(
                id=uuid4(),
                name="playwright",
                slug="browser",
                transport="stdio",
                command="server",
                resources=PluginResourcesSnapshot(
                    desktop=DesktopResourceSnapshot(activation="first_tool")
                ),
            ),
        ),
    )
    prepared = PreparedPluginRuntime(
        WorkspacePluginSnapshot(
            workspace_id=world.workspace, organization_id=uuid4(), plugins=(plugin,)
        )
    )
    runtime = McpRuntime()
    try:
        await runtime.setup(
            prepared=prepared,
            accessor=world.accessor,
            scope=RunScope(session_id="chat", user_id="7", browser_logins=logins),
        )
        registry = ToolRegistry()
        names = runtime.register_tools(registry)
        assert ("browser_login" in names) is guest_offers
        if guest_offers:
            tool = registry.get("browser_login")
            assert isinstance(tool, ScopedDesktopTool)
            inner = tool._tool
            assert isinstance(inner, BrowserLoginTool)
            assert (inner.run.chat_id, inner.run.user_id) == ("chat", "7")
            assert inner.desktop is runtime.desktop
    finally:
        await runtime.aclose()
