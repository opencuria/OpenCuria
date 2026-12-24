"""Tests for per-connection runner stream state and the byte-stream handle."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.access import stream_state
from apps.harness.access.stream_state import (
    STREAM_PAUSE_BYTES,
    STREAM_PAUSE_DEPTH,
    RunnerByteStream,
    StreamItem,
    StreamState,
)
from common import stream_diagnostics


def _state() -> StreamState:
    return StreamState("conn-1", asyncio.Queue[StreamItem]())


def test_a_new_stream_is_open_and_drained() -> None:
    state = _state()
    assert (state.closed, state.exit_code, state.close_error) == (False, None, None)
    assert state.drained.is_set()
    assert (state.queued_bytes, state.stdout_bytes, state.stderr_total) == (0, 0, 0)


def test_stderr_keeps_the_newest_bytes_and_the_full_count(monkeypatch) -> None:
    monkeypatch.setattr(stream_diagnostics, "MAX_STDERR_BUFFER_BYTES", 8)
    state = _state()
    state.append_stderr(b"")
    state.append_stderr(b"0123456")
    state.append_stderr(b"789ab")
    assert bytes(state.stderr_buf) == b"456789ab"
    assert state.stderr_total == 12
    state.append_stderr(b"cde")
    assert bytes(state.stderr_buf) == b"789abcde"
    assert state.stderr_total == 15


def test_the_stderr_excerpt_is_sanitized(monkeypatch) -> None:
    seen: list[bytes] = []
    monkeypatch.setattr(
        stream_state.stream_diagnostics,
        "sanitize_stderr_excerpt",
        lambda raw: seen.append(raw) or "clean",
    )
    state = _state()
    state.append_stderr(b"token=abc")
    assert state.stderr_excerpt() == "clean"
    assert seen == [b"token=abc"]


def _fill(state: StreamState, chunks: int) -> None:
    for _ in range(chunks):
        state.queue.put_nowait({"type": "chunk", "data": b"x", "size": 1})


def test_a_slow_consumer_pauses_by_depth_or_bytes() -> None:
    state = _state()
    _fill(state, STREAM_PAUSE_DEPTH - 1)
    state.update_drained()
    assert state.drained.is_set()
    _fill(state, 1)
    state.update_drained()
    assert not state.drained.is_set()
    light = _state()
    light.queued_bytes = STREAM_PAUSE_BYTES - 1
    light.update_drained()
    assert light.drained.is_set()
    light.queued_bytes = STREAM_PAUSE_BYTES
    light.update_drained()
    assert not light.drained.is_set()


def test_a_closed_stream_never_holds_acks() -> None:
    state = _state()
    _fill(state, STREAM_PAUSE_DEPTH)
    state.closed = True
    state.update_drained()
    assert state.drained.is_set()


class Mux:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    async def receive(self, connection_id: str) -> bytes:
        self.calls.append(("receive", connection_id))
        return b"out"

    async def send(self, connection_id: str, data: bytes) -> None:
        self.calls.append(("send", data))

    async def send_eof(self, connection_id: str) -> None:
        self.calls.append(("eof", connection_id))

    async def close(self, connection_id: str) -> None:
        self.calls.append(("close", connection_id))

    async def wait_closed(self, connection_id: str) -> int | None:
        self.calls.append(("wait", connection_id))
        return 3

    def idle(self, connection_id: str) -> bool:
        self.calls.append(("idle", connection_id))
        return True


async def test_the_handle_delegates_to_its_connection() -> None:
    mux = Mux()
    stream = RunnerByteStream(mux, "ws-1", "conn-1")
    assert (stream.workspace_id, stream.connection_id) == ("ws-1", "conn-1")
    assert await stream.receive() == b"out"
    await stream.send(b"in")
    await stream.send_eof()
    assert await stream.wait_closed() == 3
    assert stream.idle
    assert mux.calls == [
        ("receive", "conn-1"),
        ("send", b"in"),
        ("eof", "conn-1"),
        ("wait", "conn-1"),
        ("idle", "conn-1"),
    ]
    assert not stream.direct
    assert RunnerByteStream(mux, "ws-1", "conn-1", direct=True).direct


@pytest.mark.parametrize("concurrent", [False, True])
async def test_closing_is_idempotent(concurrent) -> None:
    mux = Mux()
    stream = RunnerByteStream(mux, "ws-1", "conn-1")
    if concurrent:
        await asyncio.gather(stream.aclose(), stream.aclose())
    else:
        await stream.aclose()
        await stream.aclose()
    assert mux.calls == [("close", "conn-1")]
