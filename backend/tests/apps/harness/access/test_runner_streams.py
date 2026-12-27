"""Tests for RunnerWorkspaceAccessor byte streams."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from apps.harness.access import runner_streams
from apps.harness.access.base import (
    RunnerAccessorError,
    StreamClosedError,
    WorkspaceByteStream,
)
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.runner_accessor import RunnerWorkspaceAccessor
from apps.harness.access.runner_streams import (
    fail_streams,
    route_stream_closed,
    route_stream_output,
)
from apps.harness.access.stream_state import STREAM_PAUSE_DEPTH, STREAM_QUEUE_DEPTH
from common.runner_reply_relay import ReplyDelivery
from tests.support.rendered_logs import SECRET, rendered_logs


class FakeCallTransport:
    """ACK transport: records stream control calls, auto-ACKs ok."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.auto_ack = True

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        raise AssertionError("emit should not be used for stream control")

    def call(
        self, event: str, payload: dict[str, Any], timeout: float | None = None
    ) -> Awaitable[dict[str, Any]]:
        """Acknowledge like the runner; *timeout* is the remote deadline."""
        return self.reply(event, payload)

    async def reply(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((event, payload))
        if self.auto_ack:
            return {"ok": True, **payload}
        raise TimeoutError("no ack")


def _accessor(transport: FakeCallTransport, **kwargs) -> RunnerWorkspaceAccessor:
    return RunnerWorkspaceAccessor(
        "ws-1", emit=transport.emit, call=transport.call, **kwargs
    )


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


async def test_open_process_sends_validated_start() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(
        ProcessStreamLaunch(["my-mcp", "--stdio"], env={"A": "b"})
    )
    event, payload = transport.calls[0]
    assert event == "workspace:stream_start"
    assert payload["kind"] == "process"
    assert payload["command"] == ["my-mcp", "--stdio"]
    assert payload["workdir"] == "/workspace"
    assert payload["env"] == {"A": "b"}
    assert payload["connection_id"] == stream.connection_id
    await stream.aclose()


async def test_cancelled_open_cleans_up_remote_and_routing() -> None:
    started = asyncio.Event()

    class HangingCall(FakeCallTransport):
        @override
        async def reply(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
            self.calls.append((event, payload))
            if event == "workspace:stream_start":
                started.set()
                await asyncio.Event().wait()
            closed.set()
            return {"ok": True}

    closed = asyncio.Event()
    transport = HangingCall()
    accessor = _accessor(transport)
    task = asyncio.create_task(
        accessor.open_process(ProcessStreamLaunch(["slow-mcp"], timeout=120))
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    conn = transport.calls[0][1]["connection_id"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(closed.wait(), timeout=1)
    assert conn not in accessor._streams._byte_streams
    assert transport.calls[1] == (
        "workspace:stream_close",
        {"connection_id": conn, "workspace_id": "ws-1"},
    )


async def test_open_tcp_validates_host_port() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_tcp("localhost", 8080)
    _event, payload = transport.calls[0]
    assert payload["kind"] == "tcp"
    assert payload["host"] == "localhost"
    assert payload["port"] == 8080
    assert payload["tls"] is False
    await stream.aclose()
    with pytest.raises(ValueError, match="Invalid host"):
        await accessor.open_tcp("not a host!!", 8080)
    with pytest.raises(ValueError, match="Invalid port"):
        await accessor.open_tcp("localhost", 0)


async def test_streams_tell_whether_they_are_direct_and_idle() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    relayed = await accessor.open_tcp("localhost", 8080)
    assert not relayed.direct  # Runners from before direct connections say nothing.
    await relayed.aclose()

    reply = transport.reply

    async def direct_reply(event: str, payload: dict[str, Any]) -> dict[str, Any]:
        return {**await reply(event, payload), "direct": True}

    transport.reply = direct_reply
    stream = await accessor.open_tcp("localhost", 8080)
    route = {"connection_id": stream.connection_id, "workspace_id": "ws-1"}
    assert stream.direct
    assert stream.idle
    await route_stream_output({**route, "stream": "stdout", "data": _b64(b"late")})
    assert not stream.idle
    assert await stream.receive() == b"late"
    assert stream.idle
    await route_stream_closed({**route, "exit_code": None})
    assert not stream.idle
    await stream.aclose()

    closed = await accessor.open_tcp("localhost", 8080)
    await closed.aclose()
    assert not closed.idle


async def test_receive_send_roundtrip_with_ack() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    await route_stream_output(
        {
            "connection_id": conn,
            "workspace_id": "ws-1",
            "stream": "stdout",
            "data": _b64(b"hello"),
        }
    )
    assert await stream.receive() == b"hello"
    await stream.send(b"world")
    event, payload = transport.calls[-1]
    assert event == "workspace:stream_input"
    assert base64.b64decode(payload["data"]) == b"world"
    await stream.aclose()


async def test_stderr_goes_to_callback_not_stdout() -> None:
    seen: list[bytes] = []
    transport = FakeCallTransport()
    accessor = _accessor(transport, on_stderr=lambda _conn, data: seen.append(data))
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    await route_stream_output(
        {
            "connection_id": conn,
            "workspace_id": "ws-1",
            "stream": "stderr",
            "data": _b64(b"warn"),
        }
    )
    await route_stream_output(
        {
            "connection_id": conn,
            "workspace_id": "ws-1",
            "stream": "stdout",
            "data": _b64(b"out"),
        }
    )
    assert await stream.receive() == b"out"
    assert seen == [b"warn"]
    await stream.aclose()


async def test_closed_event_resolves_eof_and_wait() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    await route_stream_closed(
        {"connection_id": conn, "workspace_id": "ws-1", "exit_code": 0}
    )
    assert await stream.receive() == b""
    assert await stream.wait_closed() == 0
    await stream.aclose()


async def test_error_close_raises() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    await route_stream_closed(
        {"connection_id": conn, "workspace_id": "ws-1", "error": "boom"}
    )
    with pytest.raises(StreamClosedError, match="boom"):
        await stream.receive()
    await stream.aclose()


async def test_cancel_via_aclose_sends_remote_close() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["sleep", "5"]))
    await stream.aclose()
    events = [event for event, _ in transport.calls]
    assert events[0] == "workspace:stream_start"
    assert events[-1] == "workspace:stream_close"
    # Idempotent: second close sends nothing new.
    before = len(transport.calls)
    await stream.aclose()
    assert len(transport.calls) == before


async def test_offline_fails_the_streams_of_matching_workspaces() -> None:
    transport = FakeCallTransport()
    stream = await _accessor(transport).open_process(ProcessStreamLaunch(["cat"]))
    other = await RunnerWorkspaceAccessor(
        "ws-2", emit=transport.emit, call=transport.call
    ).open_process(ProcessStreamLaunch(["cat"]))

    fail_streams(lambda workspace_id: workspace_id == "ws-1", "runner gone")

    with pytest.raises(StreamClosedError, match="runner gone"):
        await stream.receive()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(other.receive(), 0.05)
    await stream.aclose()
    await other.aclose()


async def test_output_that_arrives_on_another_event_loop() -> None:
    """The reply relay and the consumer of a stream may run on different loops."""
    stream = await _accessor(FakeCallTransport()).open_process(
        ProcessStreamLaunch(["cat"])
    )
    chunk = {
        "connection_id": stream.connection_id,
        "workspace_id": "ws-1",
        "stream": "stdout",
        "data": _b64(b"threaded"),
    }

    delivery = await asyncio.to_thread(lambda: asyncio.run(route_stream_output(chunk)))

    assert delivery is ReplyDelivery.ACCEPTED
    assert await asyncio.wait_for(stream.receive(), timeout=2) == b"threaded"
    await stream.aclose()


async def test_workspace_mismatch_dropped() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport, default_timeout=0.2)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    # Mismatched workspace NACKs (runner closes its side on {ok:false}).
    assert (
        await route_stream_output(
            {
                "connection_id": conn,
                "workspace_id": "other-ws",
                "stream": "stdout",
                "data": _b64(b"nope"),
            }
        )
        is ReplyDelivery.CLOSED
    )
    # Nothing enqueued: a close notice for the live stream resolves EOF.
    await route_stream_closed(
        {"connection_id": conn, "workspace_id": "ws-1", "exit_code": 0}
    )
    assert await asyncio.wait_for(stream.receive(), timeout=2) == b""
    await stream.aclose()


async def test_send_rejects_oversize() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    with pytest.raises(ValueError, match="chunk limit"):
        await stream.send(b"x" * (WorkspaceByteStream.MAX_CHUNK_SIZE + 1))
    await stream.aclose()


async def test_a_refused_open_is_logged_by_type_without_the_runner_text() -> None:
    class RefusingTransport(FakeCallTransport):
        @override
        async def reply(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
            raise RunnerAccessorError(f"runner said {SECRET}")

    accessor = _accessor(RefusingTransport())
    with rendered_logs() as logs, pytest.raises(RunnerAccessorError):
        await accessor.open_process(ProcessStreamLaunch(["srv"]))

    record = logs.assert_type_only("stream_open_failed", "RunnerAccessorError")
    assert record["command"] == "srv"


async def test_no_ack_transport_fails_closed() -> None:
    emit = AsyncMock()
    accessor = RunnerWorkspaceAccessor("ws-1", emit=emit)
    with pytest.raises(RunnerAccessorError, match="no acknowledgement"):
        await accessor.open_process(ProcessStreamLaunch(["cat"]))
    await asyncio.sleep(0)
    assert not any(
        call.args[0] == "workspace:stream_start" for call in emit.call_args_list
    )


async def test_receive_has_no_idle_timeout() -> None:
    """receive() must wait indefinitely (MCP idle); cancel closes remote."""
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    # No timeout machinery: a pending receive stays pending until data
    # arrives, however long the idle gap.
    pending = asyncio.ensure_future(stream.receive())
    await asyncio.sleep(0.05)
    assert not pending.done()
    await route_stream_output(
        {
            "connection_id": stream.connection_id,
            "workspace_id": "ws-1",
            "stream": "stdout",
            "data": _b64(b"late-data"),
        }
    )
    assert await asyncio.wait_for(pending, timeout=2) == b"late-data"
    # Cancel still triggers a remote close.
    pending2 = asyncio.ensure_future(stream.receive())
    await asyncio.sleep(0.02)
    pending2.cancel()
    await stream.aclose()
    events = [event for event, _ in transport.calls]
    assert events[-1] == "workspace:stream_close"


async def _receive_until_error(stream: WorkspaceByteStream) -> None:
    """Receive until the stream raises; a clean EOF fails the test."""
    for _ in range(80):
        if await asyncio.wait_for(stream.receive(), timeout=2) == b"":
            raise AssertionError("expected an overflow error, got EOF")


def _chunk(conn: str, data: bytes, **fields: Any) -> dict[str, Any]:
    route = {"connection_id": conn, "workspace_id": "ws-1", "stream": "stdout"}
    return {**route, "data": _b64(data), **fields}


async def test_overflowing_output_without_positions_ends_the_stream(
    monkeypatch,
) -> None:
    """LEGACY(runner-without-capabilities): such output is not sent again."""
    monkeypatch.setattr(runner_streams, "STREAM_PACE_TIMEOUT", 0)
    transport = FakeCallTransport()
    stream = await _accessor(transport).open_process(ProcessStreamLaunch(["yes"]))
    conn = stream.connection_id
    for _ in range(STREAM_QUEUE_DEPTH):
        accepted = await route_stream_output(_chunk(conn, b"x" * 100))
        assert accepted is ReplyDelivery.ACCEPTED

    overflow = await route_stream_output(_chunk(conn, b"x" * 100))

    assert overflow is ReplyDelivery.CLOSED
    # The consumer still sees the overflow error (not a silent EOF).
    with pytest.raises(StreamClosedError, match="overflow"):
        await _receive_until_error(stream)
    # The remote close was requested so no process lingers.
    await asyncio.sleep(0)
    assert transport.calls[-1][0] == "workspace:stream_close"
    await stream.aclose()


async def test_a_slow_consumer_refuses_positioned_output_until_it_catches_up(
    monkeypatch,
) -> None:
    monkeypatch.setattr(runner_streams, "STREAM_PACE_TIMEOUT", 0)
    stream = await _accessor(FakeCallTransport()).open_process(
        ProcessStreamLaunch(["yes"])
    )
    conn = stream.connection_id
    for position in range(STREAM_QUEUE_DEPTH):
        chunk = _chunk(conn, b"x", position=position)
        assert await route_stream_output(chunk) is ReplyDelivery.ACCEPTED

    late = _chunk(conn, b"y", position=STREAM_QUEUE_DEPTH)
    assert await route_stream_output(late) is ReplyDelivery.RETRY
    assert await stream.receive() == b"x"
    assert await route_stream_output(late) is ReplyDelivery.ACCEPTED
    received = [await stream.receive() for _ in range(STREAM_QUEUE_DEPTH)]
    assert b"".join(received) == b"x" * (STREAM_QUEUE_DEPTH - 1) + b"y"
    await stream.aclose()


async def test_repeated_output_counts_once() -> None:
    stream = await _accessor(FakeCallTransport()).open_process(
        ProcessStreamLaunch(["cat"])
    )
    conn = stream.connection_id
    chunks = [
        (b"hello ", 0, "stdout"),
        (b"hello ", 0, "stdout"),  # The ack was lost.
        (b"hello world", 0, "stdout"),  # It was put together with the next one.
        (b"warn", 0, "stderr"),
        (b"!", 11, "stdout"),
        (b"", 12, "stdout"),  # Asks only whether the stream has an owner.
    ]
    for data, position, label in chunks:
        chunk = _chunk(conn, data, position=position, stream=label)
        assert await route_stream_output(chunk) is ReplyDelivery.ACCEPTED
    await route_stream_closed({"connection_id": conn, "workspace_id": "ws-1"})

    received = b""
    while data := await stream.receive():
        received += data
    assert received == b"hello world!"
    await stream.aclose()


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"position": 9}, "missing"),
        ({"position": -1}, "invalid"),
        ({"data": "%%%"}, "invalid"),
        ({"stream": "bogus"}, "invalid"),
        ({"data": _b64(b"x" * (WorkspaceByteStream.MAX_CHUNK_SIZE + 1))}, "invalid"),
    ],
)
async def test_output_that_cannot_be_right_ends_the_stream(fields, error) -> None:
    transport = FakeCallTransport()
    stream = await _accessor(transport).open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    good = _chunk(conn, b"good", position=0)
    assert await route_stream_output(good) is ReplyDelivery.ACCEPTED

    bad = {**_chunk(conn, b"bad", position=4), **fields}
    assert await route_stream_output(bad) is ReplyDelivery.CLOSED

    assert await stream.receive() == b"good"
    with pytest.raises(StreamClosedError, match=error):
        await stream.receive()
    with pytest.raises(StreamClosedError, match=error):
        await stream.wait_closed()
    await asyncio.sleep(0)
    assert transport.calls[-1][0] == "workspace:stream_close"
    await stream.aclose()


async def test_an_ended_stream_acknowledges_its_notice_once_more() -> None:
    stream = await _accessor(FakeCallTransport()).open_process(
        ProcessStreamLaunch(["cat"])
    )
    notice = {"connection_id": stream.connection_id, "workspace_id": "ws-1"}
    first = await route_stream_closed({**notice, "exit_code": 3})
    assert first is ReplyDelivery.ACCEPTED
    again = await route_stream_closed({**notice, "exit_code": 3})
    assert again is ReplyDelivery.ACCEPTED
    assert [await stream.receive(), await stream.receive()] == [b"", b""]
    assert await stream.wait_closed() == 3
    late = await route_stream_output(_chunk(stream.connection_id, b"late"))
    assert late is ReplyDelivery.CLOSED
    await stream.aclose()


async def test_closing_wakes_a_waiting_consumer() -> None:
    stream = await _accessor(FakeCallTransport()).open_process(
        ProcessStreamLaunch(["cat"])
    )
    waiting = asyncio.create_task(stream.receive())
    await asyncio.sleep(0)
    await stream.aclose()
    assert await asyncio.wait_for(waiting, 1) == b""


async def test_output_ack_waits_until_consumer_drains() -> None:
    """A lagging consumer holds the ACK (runner backpressure), no overflow."""
    stream = await _accessor(FakeCallTransport()).open_process(
        ProcessStreamLaunch(["yes"])
    )
    conn = stream.connection_id
    # A consumer that keeps up never delays the ACK.
    for _ in range(STREAM_PAUSE_DEPTH - 1):
        await asyncio.wait_for(route_stream_output(_chunk(conn, b"x")), 1)

    pacing = asyncio.create_task(route_stream_output(_chunk(conn, b"x")))
    await asyncio.sleep(0.05)
    assert not pacing.done()

    assert await stream.receive() == b"x"
    assert await asyncio.wait_for(pacing, 1) is ReplyDelivery.ACCEPTED
    await stream.aclose()


async def test_the_runner_learns_that_a_stream_is_closed() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["cat"]))
    conn = stream.connection_id
    await stream.aclose()
    # Closed stream: output + closed both NACK.
    assert (
        await route_stream_output(
            {
                "connection_id": conn,
                "workspace_id": "ws-1",
                "stream": "stdout",
                "data": _b64(b"x"),
            }
        )
        is ReplyDelivery.CLOSED
    )
    assert (
        await route_stream_closed({"connection_id": conn, "workspace_id": "ws-1"})
        is ReplyDelivery.CLOSED
    )
    assert conn not in runner_streams._STREAMS_BY_CONNECTION


# -- MCP failure diagnosis: stderr excerpt + lifecycle counters ------------


async def test_stderr_excerpt_redacts_secrets() -> None:
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["srv"]))
    conn = stream.connection_id
    await route_stream_output(
        {
            "connection_id": conn,
            "workspace_id": "ws-1",
            "stream": "stderr",
            "data": _b64(b"crash; api_key=hunter2 token=abc --password s3cret\n"),
        }
    )
    await asyncio.sleep(0.05)
    excerpt = accessor.get_stream_stderr_excerpt(conn)
    assert "hunter2" not in excerpt
    assert "s3cret" not in excerpt
    assert "[redacted]" in excerpt
    await stream.aclose()


async def test_stderr_capture_keeps_newest_64k_bytes() -> None:
    """Diagnostics keep the newest bounded bytes and redact before display."""
    transport = FakeCallTransport()
    accessor = _accessor(transport)
    stream = await accessor.open_process(ProcessStreamLaunch(["srv"]))
    header = b"token=private-value\n"
    newest = header + b"z" * (64 * 1024 - len(header))
    for data in (b"x" * (64 * 1024), newest):
        chunk = _chunk(stream.connection_id, data, stream="stderr")
        assert await route_stream_output(chunk) is ReplyDelivery.ACCEPTED

    diagnostics = accessor.get_stream_diagnostics(stream.connection_id)
    assert diagnostics["stderr_bytes"] == 128 * 1024
    assert diagnostics["stderr_buffered"] == 64 * 1024
    excerpt = diagnostics["stderr_excerpt"]
    assert excerpt.startswith("token=[redacted]\nzzz")
    assert excerpt.endswith("…")
    assert len(excerpt) == 2001
    assert "private-value" not in excerpt
    assert "x" not in excerpt
    await stream.aclose()
