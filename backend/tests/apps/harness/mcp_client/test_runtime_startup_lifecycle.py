"""Startup/teardown regressions using real AnyIO scopes and MCP sessions.

Only the workspace byte-stream boundary is fake: open(), stdio pumps,
ClientSession, initialization, discovery and runtime ownership are production code.
All successful opens and their closes run in the same task, in strict LIFO order.
"""

from __future__ import annotations

import asyncio

import anyio.lowlevel
import pytest
from mcp.client.session import ClientSession
from typing_extensions import override

from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.mcp_client.discovery import McpServerHealthError
from apps.harness.mcp_client.runtime import McpRuntime
from apps.harness.tools.base import ToolRegistry
from tests.apps.harness.mcp_client.mcp_fixtures import (
    FailingRelayAccessor,
    ScriptedAccessor,
    ScriptedProcess,
    http_connection,
    prepared_servers,
    stdio_connection,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.support.rendered_logs import SECRET, rendered_logs


async def setup(runtime: McpRuntime, accessor: ScriptedAccessor) -> None:
    prepared = prepared_servers(*accessor.peers)
    await runtime.setup(
        accessor=accessor,
        prepared=prepared,
    )


async def assert_no_residual_cancellation(*, live_pumps: int = 0) -> None:
    # AnyIO cancellation is level-triggered: a leaked cancelled scope would
    # cancel this checkpoint even if the original exception was caught.
    await anyio.lowlevel.checkpoint()
    task = asyncio.current_task()
    assert task is not None
    assert task.cancelling() == 0
    assert (
        sum(
            task.get_name().startswith("mcp-stdio-pumps-")
            for task in asyncio.all_tasks()
            if not task.done()
        )
        == live_pumps
    )


@pytest.mark.parametrize("phase", ["transport", "initialize", "discovery"])
async def test_startup_deadline_is_health_error(phase: str) -> None:
    accessor = ScriptedAccessor({"bad": phase})
    conn = stdio_connection("bad", 0.05)
    with pytest.raises(McpServerHealthError, match="startup timed out") as error:
        await conn.open(accessor)
    assert isinstance(error.value.__cause__, TimeoutError)
    assert accessor.peers["bad"].reached.is_set()
    assert conn._stack is None
    assert accessor.closed == ([] if phase == "transport" else ["bad"])
    process = accessor.peers["bad"]
    assert process.close_count == (0 if phase == "transport" else 1)
    assert (process.eof_count > 0) == (phase != "transport")
    await conn.aclose()
    await conn.aclose()
    await assert_no_residual_cancellation()


@pytest.mark.parametrize("phase", ["transport", "initialize", "discovery"])
async def test_runtime_skips_later_timeout_and_closes_healthy_lifo(phase: str) -> None:
    accessor = ScriptedAccessor({"first": None, "second": None, "bad": phase})
    runtime = McpRuntime()
    try:
        await setup(runtime, accessor)
        assert [conn.server_slug for conn in runtime.connections] == ["first", "second"]
        assert all(
            isinstance(conn._session, ClientSession) for conn in runtime.connections
        )
        registry = ToolRegistry()
        assert len(runtime.register_tools(registry)) == 2
        assert len(registry.schemas()) == 2
        assert len(runtime.skipped) == 1
        assert runtime.skipped[0]["server"] == "bad"
        assert "McpServerHealthError" in runtime.skipped[0]["error"]
        assert "startup timed out" in runtime.skipped[0]["error"]
        await assert_no_residual_cancellation(live_pumps=2)
        # Earlier sessions must remain usable after the later deadline fires.
        for conn in runtime.connections:
            assert conn._session is not None
            page = await conn._session.list_tools()
            assert [tool.name for tool in page.tools] == ["echo"]
    finally:
        await runtime.aclose()
    await runtime.aclose()
    prefix = [] if phase == "transport" else ["bad"]
    assert accessor.closed == [*prefix, "second", "first"]
    assert all(accessor.peers[name].close_count == 1 for name in ("first", "second"))
    assert runtime.connections == []
    await assert_no_residual_cancellation()


class _RefusingAccessor(ScriptedAccessor):
    """The ``bad`` server's process cannot start; the runner says why."""

    @override
    async def open_process(self, launch: ProcessStreamLaunch) -> ScriptedProcess:
        if launch.command[0] == "bad":
            raise RuntimeError(f"spawn failed: {SECRET}")
        return await super().open_process(launch)


async def test_a_skipped_server_reaches_the_logs_without_its_error_text() -> None:
    accessor = _RefusingAccessor({"first": None, "bad": None})
    runtime = McpRuntime()
    try:
        with rendered_logs() as logs:
            await setup(runtime, accessor)
    finally:
        await runtime.aclose()

    (skip,) = runtime.skipped
    assert (skip["server"], skip["error_type"]) == ("bad", "RuntimeError")
    logs.assert_type_only("mcp_server_setup_skipped")
    logs.assert_secret_safe("mcp_server_skipped")
    assert logs.event("mcp_discovery_health")["skipped"] == [
        {"plugin": "plug", "server": "bad", "error_type": "RuntimeError"}
    ]


@pytest.mark.parametrize("phase", ["transport", "initialize", "discovery"])
async def test_cancelled_setup_closes_already_opened_connections(phase: str) -> None:
    accessor = ScriptedAccessor({"first": None, "second": None, "bad": phase})
    runtime = McpRuntime()

    async def owner() -> None:
        try:
            await setup(runtime, accessor)
        finally:
            await runtime.aclose()

    task = asyncio.create_task(owner())
    await asyncio.wait_for(accessor.peers["bad"].reached.wait(), timeout=2)
    assert [conn.server_slug for conn in runtime.connections] == ["first", "second"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    prefix = [] if phase == "transport" else ["bad"]
    assert accessor.closed == [*prefix, "second", "first"]
    assert all(accessor.peers[name].close_count == 1 for name in ("first", "second"))
    assert runtime.connections == []
    assert runtime.skipped == []
    assert task.cancelled()


@pytest.mark.parametrize("cancel", [False, True], ids=["deadline", "task-cancel"])
@pytest.mark.parametrize("transport", ["streamable_http", "sse"])
async def test_http_startup_stall_closes_checkpointing_stream(
    cancel: bool,
    transport: str,
) -> None:
    """HTTP SDK/httpcore teardown already shields workspace TCP cleanup."""
    from tests.apps.harness.mcp_client.mcp_fixtures import FakeByteStream

    class CheckpointStream(FakeByteStream):
        async def send_eof(self) -> None:
            await anyio.lowlevel.checkpoint()
            await super().send_eof()

        async def aclose(self) -> None:
            await anyio.lowlevel.checkpoint()
            await super().aclose()

    class Accessor(FakeAccessor):
        def __init__(self) -> None:
            super().__init__()
            self.streams: list[CheckpointStream] = []
            self.opened = asyncio.Event()

        @override
        async def open_tcp(
            self,
            host: str,
            port: int,
            *,
            tls: bool = False,
            server_hostname: str | None = None,
            timeout: float | None = None,
        ) -> CheckpointStream:
            stream = CheckpointStream([])
            self.streams.append(stream)
            self.opened.set()
            return stream

    accessor = Accessor()
    conn = stdio_connection("http", 5 if cancel else 0.05)
    conn.transport = transport
    conn.url = "http://localhost:8123/mcp"
    if cancel:
        task = asyncio.create_task(conn.open(accessor))
        await asyncio.wait_for(accessor.opened.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
    else:
        with pytest.raises(McpServerHealthError, match="startup timed out"):
            await conn.open(accessor)
    assert accessor.streams
    assert all(s.eof_sent and s.closed for s in accessor.streams)
    assert conn._stack is None
    await assert_no_residual_cancellation()


async def test_sdk_child_failure_is_health_error_not_cancellation() -> None:
    accessor = FailingRelayAccessor({})
    conn = http_connection()
    with pytest.raises(McpServerHealthError, match="startup failed") as error:
        await conn.open(accessor)
    assert isinstance(error.value.__cause__, OSError)
    assert "workspace relay refused" in str(error.value.__cause__)
    assert conn._stack is None
    await assert_no_residual_cancellation()


async def test_external_cancel_wins_over_concurrent_sdk_child_failure() -> None:
    accessor = FailingRelayAccessor({}, hold=True)
    conn = http_connection()
    task = asyncio.create_task(conn.open(accessor))
    await asyncio.wait_for(accessor.tcp_reached.wait(), timeout=2)
    accessor.release.set()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert conn._stack is None
    await assert_no_residual_cancellation()
