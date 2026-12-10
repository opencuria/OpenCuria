"""Tests for the MCP stdio adapter over fake WorkspaceByteStreams.

Protocol initialize/list_tools/call_tool against a minimal fake
JSON-RPC MCP server, plus fragmented lines, invalid/oversize JSON,
and cancellation/close semantics.
"""

from __future__ import annotations

import asyncio
import json

import anyio
import mcp.types as types
import pytest
import structlog
from mcp.client.session import ClientSession
from mcp.shared.message import SessionMessage

from apps.harness.access.base import (
    RunnerAccessorError,
    StreamClosedError,
    WorkspaceByteStream,
)
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.mcp_client.stdio import (
    MAX_STDIO_LINE_BYTES,
    workspace_stdio_client,
)
from tests.support.rendered_logs import SECRET, rendered_logs


class FakeByteStream:
    """In-memory WorkspaceByteStream double (client <-> fake server)."""

    def __init__(self) -> None:
        self.to_client: asyncio.Queue[bytes] = asyncio.Queue()
        self.to_server: asyncio.Queue[bytes] = asyncio.Queue()
        self.eof_sent = False
        self.closed = False

    async def receive(self) -> bytes:
        return await self.to_client.get()

    async def send(self, data: bytes) -> None:
        self.to_server.put_nowait(bytes(data))

    async def send_eof(self) -> None:
        self.eof_sent = True

    async def aclose(self) -> None:
        self.closed = True


class FakeAccessor:
    """Accessor double recording open_process calls."""

    def __init__(self, stream: FakeByteStream) -> None:
        self.stream = stream
        self.opened: list[tuple[list[str], str, dict[str, str], float | None]] = []

    async def open_process(self, launch: ProcessStreamLaunch):
        self.opened.append(
            (
                list(launch.command),
                launch.workdir,
                dict(launch.env or {}),
                launch.timeout,
            )
        )
        return self.stream


def _result(mid, payload):
    return {"jsonrpc": "2.0", "id": mid, "result": payload}


def _response_id(message: SessionMessage) -> types.RequestId:
    """Return the id of a delivered JSON-RPC response."""
    root = message.message.root
    assert isinstance(root, types.JSONRPCResponse)
    return root.id


async def _fake_mcp_server(
    stream: FakeByteStream, tools: list[dict[str, object]] | None = None
):
    """Minimal JSON-RPC MCP server answering initialize/list/call."""
    tools = (
        tools
        if tools is not None
        else [
            {
                "name": "echo",
                "description": "echo it",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                },
            }
        ]
    )
    buf = b""
    while True:
        chunk = await stream.to_server.get()
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if not line.strip():
                continue
            try:
                req = json.loads(line)
            except ValueError:
                continue
            mid = req.get("id")
            method = req.get("method")
            if method == "notifications/initialized":
                continue
            if mid is None:
                continue
            if method == "initialize":
                resp = _result(
                    mid,
                    {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "fake", "version": "1"},
                    },
                )
            elif method == "tools/list":
                resp = _result(mid, {"tools": tools})
            elif method == "tools/call":
                args = (req.get("params") or {}).get("arguments", {})
                resp = _result(
                    mid,
                    {"content": [{"type": "text", "text": f"echo:{args.get('text')}"}]},
                )
            else:
                resp = _result(mid, {})
            stream.to_client.put_nowait((json.dumps(resp) + "\n").encode())


async def test_stdio_protocol_initialize_list_call():
    stream = FakeByteStream()
    accessor = FakeAccessor(stream)
    async with anyio.create_task_group() as task_group:
        task_group.start_soon(_fake_mcp_server, stream)
        async with (
            workspace_stdio_client(
                accessor,
                ProcessStreamLaunch(["fake-mcp", "--flag"], "/workspace", {"A": "b"}),
            ) as (read, write),
            ClientSession(read, write) as session,
        ):
            init = await session.initialize()
            assert init.serverInfo.name == "fake"
            listed = await session.list_tools()
            assert [t.name for t in listed.tools] == ["echo"]
            result = await session.call_tool("echo", {"text": "hi"})
            block = result.content[0]
            assert isinstance(block, types.TextContent)
            assert block.text == "echo:hi"
        task_group.cancel_scope.cancel()
    assert accessor.opened == [(["fake-mcp", "--flag"], "/workspace", {"A": "b"}, None)]
    assert stream.eof_sent is True
    assert stream.closed is True


async def test_stdio_fragmented_lines_reassembled():
    stream = FakeByteStream()
    accessor = FakeAccessor(stream)
    response = (
        json.dumps(
            _result(
                1,
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "serverInfo": {"name": "frag", "version": "1"},
                },
            )
        )
        + "\n"
    ).encode()
    halves = [response[:10], response[10:25], response[25:], b""]

    async def _feed():
        for part in halves:
            await stream.to_client.put(part)

    async def _answer_calls():
        # Answer the initialized notification + any tool calls generically.
        buf = b""
        while True:
            chunk = await stream.to_server.get()
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                if not line.strip():
                    continue
                req = json.loads(line)
                if req.get("method") == "notifications/initialized":
                    continue

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(_feed)
        task_group.start_soon(_answer_calls)
        async with workspace_stdio_client(accessor, ProcessStreamLaunch(["frag"])) as (
            read,
            _write,
        ):
            message = await read.receive()
            assert isinstance(message, SessionMessage)
            assert _response_id(message) == 1
        task_group.cancel_scope.cancel()


async def test_stdio_invalid_json_delivered_as_exception():
    stream = FakeByteStream()
    accessor = FakeAccessor(stream)
    good = (
        json.dumps(
            _result(
                "req-7",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "serverInfo": {"name": "g", "version": "1"},
                },
            )
        )
        + "\n"
    ).encode()

    async def _feed():
        await stream.to_client.put(b"this is not json\n")
        await stream.to_client.put(good)
        await stream.to_client.put(b"")

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(_feed)
        async with workspace_stdio_client(accessor, ProcessStreamLaunch(["bad"])) as (
            read,
            _write,
        ):
            first = await read.receive()
            assert isinstance(first, Exception)
            second = await read.receive()
            assert isinstance(second, SessionMessage)
            assert _response_id(second) == "req-7"
        task_group.cancel_scope.cancel()


async def test_stdio_framing_failure_closes_without_drain():
    """After a framing failure the reader stops (no endless drain)."""
    stream = FakeByteStream()
    accessor = FakeAccessor(stream)
    big_line = b"x" * (MAX_STDIO_LINE_BYTES + 16) + b"\n"

    async def _feed():
        await stream.to_client.put(big_line)
        # A babbling server keeps sending after the failure: the fixed
        # reader must NOT drain this — it breaks out instead.
        await stream.to_client.put(b"after-failure-payload\n")
        await stream.to_client.put(b"")

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(_feed)
        async with workspace_stdio_client(accessor, ProcessStreamLaunch(["big"])) as (
            read,
            _write,
        ):
            with anyio.fail_after(10):
                message = await read.receive()
                assert isinstance(message, Exception)
                assert "8MiB" in str(message)
        task_group.cancel_scope.cancel()
    assert stream.closed is True


async def test_stdio_cancellation_closes_stream():
    stream = FakeByteStream()
    accessor = FakeAccessor(stream)
    entered = anyio.Event()
    release = anyio.Event()

    async def _run_client():
        async with workspace_stdio_client(accessor, ProcessStreamLaunch(["hang"])) as (
            _read,
            _write,
        ):
            entered.set()
            await release.wait()

    async with anyio.create_task_group() as task_group:
        task_group.start_soon(_run_client)
        await entered.wait()
        task_group.cancel_scope.cancel()
    assert stream.eof_sent is True
    assert stream.closed is True


async def test_stdio_teardown_closes_the_session_streams():
    """The session's ends close too, like the SDK's own stdio_client."""
    stream = FakeByteStream()
    accessor = FakeAccessor(stream)
    message = SessionMessage(
        types.JSONRPCMessage(types.JSONRPCNotification(jsonrpc="2.0", method="x"))
    )

    async with workspace_stdio_client(accessor, ProcessStreamLaunch(["idle"])) as (
        read,
        write,
    ):
        pass

    with pytest.raises(anyio.ClosedResourceError):
        await read.receive()
    with pytest.raises(anyio.ClosedResourceError):
        await write.send(message)
    assert stream.closed is True


async def test_stdio_writer_splits_large_json_rpc_frames():
    class BoundedStream(FakeByteStream):
        async def send(self, data: bytes) -> None:
            assert 0 < len(data) <= WorkspaceByteStream.MAX_CHUNK_SIZE
            await super().send(data)

    stream = BoundedStream()
    accessor = FakeAccessor(stream)
    large_text = "x" * (WorkspaceByteStream.MAX_CHUNK_SIZE * 2)
    async with workspace_stdio_client(accessor, ProcessStreamLaunch(["cap"])) as (
        _read,
        write,
    ):
        request = types.JSONRPCRequest(
            jsonrpc="2.0", id=1, method="ping", params={"text": large_text}
        )
        await write.send(SessionMessage(types.JSONRPCMessage(request)))
        chunks = []
        while True:
            chunk = await asyncio.wait_for(stream.to_server.get(), 2)
            chunks.append(chunk)
            if chunk.endswith(b"\n"):
                break
        assert len(chunks) >= 3
        assert json.loads(b"".join(chunks))["params"]["text"] == large_text


class FailingByteStream(FakeByteStream):
    """Stream whose next receive raises *error*."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def receive(self) -> bytes:
        raise self.error


@pytest.mark.parametrize(
    "error",
    [StreamClosedError("runner closed it"), RunnerAccessorError("runner offline")],
)
async def test_stdio_transport_failure_delivers_one_generic_error(error):
    """A failed stream reaches the session as one secret-free transport error."""
    stream = FailingByteStream(error)
    with structlog.testing.capture_logs() as logs:
        async with workspace_stdio_client(
            FakeAccessor(stream), ProcessStreamLaunch(["srv"])
        ) as (read, _write):
            with anyio.fail_after(5):
                message = await read.receive()
                assert isinstance(message, ValueError)
                assert "transport error" in str(message)
                with pytest.raises(anyio.EndOfStream):
                    await read.receive()
    assert not [entry for entry in logs if entry["event"] == "mcp_stdio_pumps_failed"]
    assert stream.closed is True


async def test_a_closed_stream_is_logged_by_type_without_the_close_reason():
    stream = FailingByteStream(StreamClosedError(f"runner closed it: {SECRET}"))
    with rendered_logs() as logs:
        async with workspace_stdio_client(
            FakeAccessor(stream), ProcessStreamLaunch(["srv"])
        ) as (read, _write):
            with anyio.fail_after(5):
                assert isinstance(await read.receive(), ValueError)

    logs.assert_type_only("mcp_stdio_stream_closed", "StreamClosedError")


async def test_stdio_pump_bug_ends_the_stream_and_is_logged():
    """A programming error is not disguised as a transport error."""
    stream = FailingByteStream(TypeError("bug"))
    with structlog.testing.capture_logs() as logs:
        async with workspace_stdio_client(
            FakeAccessor(stream), ProcessStreamLaunch(["srv"])
        ) as (read, _write):
            with anyio.fail_after(5), pytest.raises(anyio.EndOfStream):
                await read.receive()
    failures = [entry for entry in logs if entry["event"] == "mcp_stdio_pumps_failed"]
    assert len(failures) == 1
    assert failures[0]["exc_info"] is True
    assert stream.closed is True


async def test_stdio_output_after_the_session_left_is_dropped_quietly():
    """Output the session no longer reads ends the reader without an error."""
    stream = FakeByteStream()
    line = (json.dumps(_result(1, {})) + "\n").encode()
    with structlog.testing.capture_logs() as logs:
        async with workspace_stdio_client(
            FakeAccessor(stream), ProcessStreamLaunch(["srv"])
        ) as (read, _write):
            await read.aclose()
            await stream.to_client.put(line)
            await asyncio.sleep(0.05)
    assert not [entry for entry in logs if entry["event"] == "mcp_stdio_pumps_failed"]
    assert stream.eof_sent is True


class RefusingByteStream(FakeByteStream):
    """Stream that refuses every write and its half-close with a quoting error."""

    def __init__(self) -> None:
        super().__init__()
        self.refused = asyncio.Event()

    async def send(self, data: bytes) -> None:
        self.refused.set()
        raise RunnerAccessorError(f"runner quoted {SECRET}")

    async def send_eof(self) -> None:
        raise StreamClosedError(f"half-close quoted {SECRET}")


async def test_write_and_close_failures_are_logged_without_their_text():
    stream = RefusingByteStream()
    message = SessionMessage(
        types.JSONRPCMessage(types.JSONRPCNotification(jsonrpc="2.0", method="x"))
    )
    with rendered_logs() as logs:
        async with workspace_stdio_client(
            FakeAccessor(stream), ProcessStreamLaunch(["srv"])
        ) as (_read, write):
            await write.send(message)
            await asyncio.wait_for(stream.refused.wait(), 5)
            await asyncio.sleep(0)

    logs.assert_secret_safe("mcp_stdio_write_failed", error="RunnerAccessorError")
    logs.assert_secret_safe("mcp_stdio_close_step_failed", error="StreamClosedError")
