"""Tests for per-connection runner stream state and the byte-stream handle."""

from __future__ import annotations

import asyncio

import pytest

from apps.harness.access import stream_state
from apps.harness.access.stream_state import (
    STREAM_PAUSE_BYTES,
    STREAM_PAUSE_DEPTH,
    STREAM_QUEUE_BYTES,
    STREAM_QUEUE_DEPTH,
    Intake,
    RunnerByteStream,
    StreamState,
)
from common import stream_diagnostics


def _state() -> StreamState:
    return StreamState("conn-1")


def test_a_new_stream_is_open_and_drained() -> None:
    state = _state()
    assert (state.closed, state.exit_code, state.close_error) == (False, None, None)
    assert state.drained.is_set()
    assert (state.queued_bytes, state.received) == (0, {"stdout": 0, "stderr": 0})


def test_stderr_keeps_the_newest_bytes_and_the_full_count(monkeypatch) -> None:
    monkeypatch.setattr(stream_diagnostics, "MAX_STDERR_BUFFER_BYTES", 8)
    state = _state()
    for data in (b"", b"0123456", b"789ab"):
        assert state.accept("stderr", data, None) is Intake.TAKEN
    assert bytes(state.stderr_buf) == b"456789ab"
    state.accept("stderr", b"cde", None)
    assert bytes(state.stderr_buf) == b"789abcde"
    diagnostics = state.diagnostics()
    assert (diagnostics["stderr_bytes"], diagnostics["stderr_buffered"]) == (15, 8)
    assert diagnostics["stdout_bytes"] == 0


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


def test_positions_drop_known_bytes_and_reveal_missing_ones() -> None:
    state = _state()
    assert state.accept("stdout", b"abc", 0) is Intake.TAKEN
    assert state.accept("stdout", b"abc", 0) is Intake.TAKEN
    assert state.accept("stdout", b"bcde", 1) is Intake.TAKEN
    assert state.accept("stdout", b"g", 6) is Intake.GAP
    # Both outputs are counted on their own.
    assert state.accept("stderr", b"x", 0) is Intake.TAKEN
    assert state.received == {"stdout": 5, "stderr": 1}
    queued = [state.queue.get_nowait() for _ in range(state.queue.qsize())]
    assert [item.get("data") for item in queued] == [b"abc", b"de", b"x"]


async def test_a_full_queue_refuses_until_the_consumer_took_something() -> None:
    state = _state()
    for index in range(STREAM_QUEUE_DEPTH):
        assert state.accept("stdout", b"x", index) is Intake.TAKEN
    assert state.accept("stdout", b"y", STREAM_QUEUE_DEPTH) is Intake.FULL
    # What is known already needs no room.
    assert state.accept("stdout", b"x", 0) is Intake.TAKEN
    await state.take()
    assert state.accept("stdout", b"y", STREAM_QUEUE_DEPTH) is Intake.TAKEN

    heavy = _state()
    heavy.accept("stdout", b"x" * STREAM_QUEUE_BYTES, 0)
    assert heavy.accept("stdout", b"y", STREAM_QUEUE_BYTES) is Intake.FULL


async def test_a_slow_consumer_pauses_by_depth_or_bytes() -> None:
    state = _state()
    for _ in range(STREAM_PAUSE_DEPTH - 1):
        state.accept("stdout", b"x", None)
    assert state.drained.is_set()
    state.accept("stdout", b"x", None)
    assert not state.drained.is_set()
    await state.take()
    assert state.drained.is_set()

    heavy = _state()
    heavy.accept("stdout", b"x" * (STREAM_PAUSE_BYTES - 1), None)
    assert heavy.drained.is_set()
    heavy.accept("stdout", b"x", None)
    assert not heavy.drained.is_set()


async def test_the_end_follows_all_queued_output_and_never_holds_acks() -> None:
    state = _state()
    for _ in range(STREAM_QUEUE_DEPTH):
        state.accept("stdout", b"x", None)
    state.finish(error="gone")
    state.finish(exit_code=0)
    assert state.drained.is_set()
    assert state.close_event.is_set()
    assert (state.close_error, state.exit_code) == ("gone", None)
    items = [await state.take() for _ in range(STREAM_QUEUE_DEPTH + 1)]
    assert [item.get("type") for item in items[-2:]] == ["chunk", "closed"]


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
