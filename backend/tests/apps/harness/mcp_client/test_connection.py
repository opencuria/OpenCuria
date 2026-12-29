"""Tests for one MCP server connection: startup, exposure, calls and lifecycle."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

import pytest
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.computer_use.desktop_leases import DesktopLease
from apps.harness.mcp_client import discovery
from apps.harness.mcp_client.connection import McpServerConnection
from apps.harness.mcp_client.discovery import DiscoveredMcpTool, McpServerHealthError
from apps.harness.permissions.approvals import Approval
from apps.harness.tools.base import ToolError
from tests.apps.harness.mcp_client.mcp_fixtures import (
    ScriptedAccessor,
    ScriptedProcess,
    stdio_connection,
)
from tests.support.rendered_logs import SECRET, rendered_logs

LIFECYCLE_POLICY: dict[str, object] = {
    "internal_tools": ["turn_ended"],
    "on_run_end": "turn_ended",
}


class Peer(ScriptedProcess):
    """A scripted MCP server that also answers tool calls and pings."""

    def __init__(self, name: str = "srv", stall: str | None = None) -> None:
        super().__init__(name, stall, [])
        self.calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        self.release = asyncio.Event()
        self.release.set()
        self.active = 0
        self.max_active = 0
        self.fail_initialize = False
        self.answer_pings = True
        self.error_tools: set[str] = set()
        self.listed_tools: list[dict[str, Any]] | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    @override
    async def send(self, data: bytes) -> None:
        request = json.loads(data)
        method = request["method"]
        if method == "initialize" and self.fail_initialize:
            self.methods.append(method)
            await self._answer(request["id"], error={"code": -32603, "message": "no"})
        elif method == "tools/list" and self.listed_tools is not None:
            self.methods.append(method)
            await self._answer(request["id"], result={"tools": self.listed_tools})
        elif method == "tools/call":
            self.methods.append(method)
            task = asyncio.create_task(self._call(request))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif method == "ping":
            self.methods.append(method)
            if self.answer_pings:
                await self._answer(request["id"], result={})
        else:
            await super().send(data)

    async def _call(self, request: dict[str, Any]) -> None:
        params = request["params"]
        name, args = params["name"], params.get("arguments") or {}
        meta = (params.get("_meta") or {}).get("opencuria/context", {})
        self.calls.append((name, args, meta))
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if name != "turn_ended":
                await self.release.wait()
        finally:
            self.active -= 1
        await self._answer(
            request["id"],
            result={
                "content": [{"type": "text", "text": f"{name}:{json.dumps(args)}"}],
                "isError": name in self.error_tools,
            },
        )

    async def _answer(
        self,
        request_id: int,
        *,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        message.update({"error": error} if error is not None else {"result": result})
        await self.replies.put(json.dumps(message).encode() + b"\n")

    def turn_events(self) -> list[tuple[str, str]]:
        return [
            (args["turn_id"], args["hook_event_name"])
            for name, args, _meta in self.calls
            if name == "turn_ended"
        ]


def _world(stall: str | None = None) -> tuple[ScriptedAccessor, Peer]:
    accessor = ScriptedAccessor({})
    peer = Peer("srv", stall)
    accessor.peers["srv"] = peer
    return accessor, peer


@asynccontextmanager
async def _opened() -> AsyncGenerator[tuple[McpServerConnection, Peer]]:
    """Open and close the connection in the test's own task (SDK scopes)."""
    accessor, peer = _world()
    connection = stdio_connection("srv", timeout=5)
    connection.tool_policy = dict(LIFECYCLE_POLICY)
    connection.run_context = {"session_id": "chat", "turn_id": "turn-1"}
    await connection.open(accessor)
    try:
        yield connection, peer
    finally:
        peer.release.set()
        await connection.aclose()


def _tool(name: str) -> DiscoveredMcpTool:
    return DiscoveredMcpTool(
        name=name,
        namespaced_name=f"mcp_plug_srv_{name}",
        description="",
        input_schema={"type": "object"},
        title=name,
    )


async def test_open_starts_the_session_and_discovers_tools() -> None:
    accessor, peer = _world()
    connection = stdio_connection("srv", timeout=5)

    tools = await connection.open(accessor)

    assert [tool.name for tool in tools] == ["echo"]
    assert tools[0].namespaced_name.endswith("echo")
    assert peer.methods[:3] == ["initialize", "notifications/initialized", "tools/list"]
    assert connection.healthy
    await connection.aclose()
    assert peer.close_count == 1


@pytest.mark.parametrize("stall", ["transport", "initialize", "discovery"])
async def test_a_stalled_startup_times_out_as_a_health_error(stall) -> None:
    accessor, _peer = _world(stall)
    connection = stdio_connection("srv", timeout=0.2)

    with pytest.raises(McpServerHealthError, match=r"startup timed out after 0\.2s"):
        await connection.open(accessor)


async def test_a_failed_initialize_is_a_health_error() -> None:
    accessor, peer = _world()
    peer.fail_initialize = True
    connection = stdio_connection("srv", timeout=5)

    with (
        capture_logs() as logs,
        pytest.raises(McpServerHealthError, match="plug/srv initialize failed"),
    ):
        await connection.open(accessor)

    assert "mcp_server_open_failed" in [log["event"] for log in logs]


async def test_a_failed_startup_logs_the_error_type_without_server_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    accessor, peer = _world()
    # The size refusal quotes the tool name the server chose.
    monkeypatch.setattr(discovery, "MAX_SCHEMA_SERIALIZED_BYTES", 8)
    peer.listed_tools = [{"name": f"tool-{SECRET}", "inputSchema": {"type": "object"}}]
    connection = stdio_connection("srv", timeout=5)

    with rendered_logs() as logs, pytest.raises(McpServerHealthError, match=SECRET):
        await connection.open(accessor)

    logs.assert_type_only("mcp_server_open_failed", "McpServerHealthError")


async def test_a_failing_startup_unwind_logs_types_without_their_text() -> None:
    connection = stdio_connection("srv", timeout=5)
    stack = AsyncExitStack()

    async def failing_exit(*_exc_info: object) -> None:
        raise ExceptionGroup("teardown", [RuntimeError(f"close said {SECRET}")])

    stack.push_async_exit(failing_exit)
    with rendered_logs() as logs:
        failure = McpServerHealthError("startup failed")
        assert await connection._unwind_failed_start(stack, failure) is False

    logs.assert_secret_safe("mcp_server_open_close_failed", error="ExceptionGroup")
    record = logs.event("mcp_server_open_close_failed")
    assert (record["error_type"], record["cause_type"]) == (
        "ExceptionGroup",
        "RuntimeError",
    )


def test_the_transport_target_carries_copies_and_bounded_timeouts() -> None:
    connection = stdio_connection("srv", timeout=0)
    connection.transport = " STDIO "
    connection.env = {"TOKEN": "secret"}
    connection.request_timeout_seconds = 0

    target = connection.transport_target()
    connection.env["TOKEN"] = "changed"

    assert target.stdio is not None
    assert target.http is not None
    assert target.kind == "stdio"
    assert target.stdio.command == ["srv"]
    assert target.stdio.env == {"TOKEN": "secret"}
    assert target.stdio.timeout == 30.0
    assert target.http.request_timeout == 60.0
    assert target.http.oauth is None
    assert target.builtin is None
    assert "secret" not in repr(connection)


def test_the_builtin_scope_and_oauth_binding_need_their_ids() -> None:
    connection = stdio_connection("srv", timeout=5)
    connection.workspace_id, connection.organization_id = uuid.uuid4(), uuid.uuid4()
    connection.oauth_credential_id = uuid.uuid4()
    connection.run_context = {"session_id": "chat", "mode": "plan", "user_id": "42"}

    target = connection.transport_target()

    assert target.builtin is not None
    assert (
        target.builtin.session_id,
        target.builtin.mode,
        target.builtin.user_id,
    ) == ("chat", "plan", "42")
    assert target.http is not None
    assert target.http.oauth is not None
    assert target.http.oauth.credential_id == connection.oauth_credential_id
    connection.organization_id = None
    assert connection.transport_target().builtin is None


def test_the_builtin_scope_without_a_run_user_acts_for_the_owner() -> None:
    connection = stdio_connection("srv", timeout=5)
    connection.workspace_id, connection.organization_id = uuid.uuid4(), uuid.uuid4()
    connection.run_context = {"session_id": "chat", "mode": "build", "user_id": None}

    target = connection.transport_target()

    assert target.builtin is not None
    assert target.builtin.user_id == ""


def test_model_tools_follow_the_exposure_policy() -> None:
    connection = stdio_connection("srv", timeout=5)
    connection.tools = [_tool("read"), _tool("write"), _tool("turn_ended")]

    connection.tool_policy = {"internal_tools": ["turn_ended"]}
    assert [tool.name for tool in connection.model_tools()] == ["read", "write"]
    connection.tool_policy = {"exposed_tools": ["write"], "internal_tools": []}
    assert [tool.name for tool in connection.model_tools()] == ["write"]
    connection.tool_policy = {"exposed_tools": ["missing"]}
    with pytest.raises(McpServerHealthError, match="missing from discovery"):
        connection.model_tools()
    # Hidden tools never reach the model, discovered or not.
    connection.tool_policy = {
        "hidden_tools": ["write", "absent"],
        "internal_tools": ["turn_ended"],
    }
    assert [tool.name for tool in connection.model_tools()] == ["read"]


def test_the_computer_use_desktop_tool_counts_as_discovered() -> None:
    connection = stdio_connection("cua_repl", timeout=5)
    connection.plugin_slug = "computer-use"
    connection.tools = [_tool("js")]
    connection.tool_policy = {"exposed_tools": ["js", "desktop"]}

    assert [tool.name for tool in connection.model_tools()] == ["js"]
    connection.plugin_slug = "other"
    with pytest.raises(McpServerHealthError):
        connection.model_tools()


async def test_a_call_returns_the_normalized_result_with_the_run_context() -> None:
    async with _opened() as (connection, peer):
        result = await connection.call_tool("echo", {"text": "hi"})

        assert result.output == 'echo:{"text": "hi"}'
        assert peer.calls == [
            ("echo", {"text": "hi"}, {"session_id": "chat", "turn_id": "turn-1"})
        ]


async def test_calls_to_one_server_are_serialized() -> None:
    async with _opened() as (connection, peer):
        peer.release.clear()

        calls = [
            asyncio.create_task(connection.call_tool("echo", {"n": n})) for n in (1, 2)
        ]
        await asyncio.sleep(0.05)
        assert len(peer.calls) == 1
        peer.release.set()
        await asyncio.gather(*calls)

        assert peer.max_active == 1
        assert len(peer.calls) == 2


async def test_refused_calls() -> None:
    async with _opened() as (connection, peer):
        peer.error_tools.add("echo")

        with pytest.raises(ToolError, match="Internal lifecycle tools"):
            await connection.call_tool("turn_ended", {})
        with pytest.raises(ToolError):
            await connection.call_tool("echo", {})
        connection.healthy = False
        with pytest.raises(ToolError, match="MCP connection is closed"):
            await connection.call_tool("echo", {})
        await connection.aclose()
        with pytest.raises(ToolError, match="is not connected"):
            await connection.call_tool("echo", {})
        # The internal lifecycle tool was never forwarded for the agent.
        assert [name for name, _args, _meta in peer.calls] == ["echo"]


async def test_a_call_over_its_budget_interrupts_the_turn() -> None:
    async with _opened() as (connection, peer):
        connection.request_timeout_seconds = 0.1
        peer.release.clear()

        with pytest.raises(ToolError, match=r"timed out after 0\.1s"):
            await connection.call_tool("echo", {})

        assert peer.turn_events() == [("turn-1", "Interrupt")]


@pytest.mark.parametrize(
    ("kind", "timeout_ms", "budget"),
    [
        ("computeruse", 120_000, 135.0),
        ("computeruse", 1_000, 60.0),
        ("computeruse", True, 60.0),
        ("computeruse", 2_147_483_648, 60.0),
        ("mcp", 120_000, 60.0),
    ],
)
def test_computer_use_calls_extend_their_budget(kind, timeout_ms, budget) -> None:
    connection = stdio_connection("srv", timeout=5)
    connection.request_timeout_seconds = 60
    connection.tool_policy = {"desktop_kind": kind}

    assert connection._call_timeout({"timeout_ms": timeout_ms}) == budget


async def test_approval_checks_fail_closed() -> None:
    connection = stdio_connection("srv", timeout=5)
    assert await connection.approval("x", {}) is None

    async def asks(tool: str, arguments: dict[str, Any]) -> Approval | None:
        return Approval(f"{tool} writes {arguments['path']}")

    async def broken(tool: str, arguments: dict[str, Any]) -> Approval | None:
        raise RuntimeError("policy store down")

    connection._approval_check = asks
    assert await connection.approval("write", {"path": "a"}) == (
        Approval("write writes a")
    )
    connection._approval_check = broken
    with capture_logs() as logs:
        first = await connection.approval("write", {})
        again = await connection.approval("write", {})
    assert first is not None
    assert first.reason == "OpenCuria could not check this call"
    assert first != again, "a remembered answer must not cover the next call"
    assert [log["event"] for log in logs] == ["mcp_approval_check_failed"] * 2


async def test_check_alive_pings_the_server() -> None:
    async with _opened() as (connection, peer):
        assert await connection.check_alive(1) is True
        peer.answer_pings = False
        assert await connection.check_alive(0.1) is False
        peer.answer_pings = True
        connection.healthy = False
        assert await connection.check_alive(1) is False
        assert await stdio_connection("srv", timeout=5).check_alive(1) is False


async def test_the_turn_ends_once_per_run_and_interrupts_once_per_operation() -> None:
    async with _opened() as (connection, peer):
        await connection.notify_turn_ended("Interrupt")
        await connection.notify_turn_ended("Interrupt")
        await connection.notify_turn_ended()
        await connection.notify_turn_ended()
        connection.begin_run({"session_id": "chat", "turn_id": "turn-2"})
        await connection.notify_turn_ended()

        assert peer.turn_events() == [
            ("turn-1", "Interrupt"),
            ("turn-1", "Stop"),
            ("turn-2", "Stop"),
        ]


async def test_an_unconfirmed_turn_end_marks_the_connection_unhealthy() -> None:
    async with _opened() as (connection, peer):
        # The server's error text quotes the turn it was told about.
        connection.begin_run({"session_id": "chat", "turn_id": f"turn-{SECRET}"})
        peer.error_tools.add("turn_ended")

        with rendered_logs() as logs:
            await connection.notify_turn_ended()

        assert connection.healthy is False
        logs.assert_secret_safe("mcp_lifecycle_unconfirmed", error="ToolError")


async def test_servers_without_a_lifecycle_tool_get_no_turn_events() -> None:
    async with _opened() as (connection, peer):
        connection.tool_policy = {}

        await connection.notify_turn_ended()
        await connection.call_tool("echo", {})

        assert peer.turn_events() == []
        assert peer.calls[-1][2] == {}


async def test_finish_and_close_are_idempotent() -> None:
    async with _opened() as (connection, peer):
        await connection.finish()
        await connection.finish()
        await connection.aclose()
        await connection.aclose()

        assert peer.turn_events() == [("turn-1", "Stop")]
        assert peer.close_count == 1
        assert connection.recording_path == ""


class RecordingAccessor(ScriptedAccessor):
    """Answers the recording RPCs of a finished run."""

    def __init__(self, answer: dict[str, Any] | Exception) -> None:
        super().__init__({})
        self.answer = answer
        self.actions: list[tuple[str, dict[str, Any]]] = []

    @override
    async def desktop_action(
        self,
        action: str,
        args: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        self.actions.append((action, dict(args or {})))
        if isinstance(self.answer, Exception):
            raise self.answer
        return dict(self.answer)


RECORDING = "/workspace/.opencuria/computeruse/run-1/session.mp4"


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        ({"ok": True}, RECORDING),
        ({"ok": False}, ""),
        (TimeoutError(f"slow {SECRET}"), ""),
    ],
)
async def test_finish_stops_the_recording_once_and_keeps_a_confirmed_path(
    answer, kept
) -> None:
    accessor = RecordingAccessor(answer)
    peer = Peer("srv")
    accessor.peers["srv"] = peer
    connection = stdio_connection("srv", timeout=5)
    await connection.open(accessor)
    lease = DesktopLease(accessor, kind="computeruse", owner_id="run-1")
    connection.desktop_lease = lease
    connection._recording_path = RECORDING
    try:
        with rendered_logs() as logs:
            await connection.finish()
            await connection.finish()
    finally:
        connection.desktop_lease = None
        await connection.aclose()

    assert accessor.actions == [("record_stop", {"run_id": "run-1", **lease.owner})]
    assert connection.recording_path == kept
    failed = isinstance(answer, Exception)
    assert len(logs.events("mcp_recording_close_failed")) == (1 if failed else 0)
    if failed:
        logs.assert_secret_safe("mcp_recording_close_failed", error="TimeoutError")
