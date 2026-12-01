"""Runner messages stay within the backend's Socket.IO frame limit."""

from __future__ import annotations

import base64
from types import SimpleNamespace

import pytest
from socketio import packet

from src.application import RunnerApplication
from src.config import RunnerSettings
from src.interfaces.file_transfers import CHUNK_B64_SIZE, emit_chunked_result
from src.interfaces.websocket.connection import (
    MAX_RAW_BYTES_PER_FRAME,
    SOCKETIO_MAX_FRAME_BYTES,
    BoundedPacket,
)
from src.service import WorkspaceService
from src.services.files import FILE_READ_ABSOLUTE_MAX_SIZE
from src.services.harness_exec import HARNESS_STREAM_LIMIT


def _frame_bytes(data: dict, event: str = "event") -> int:
    encoded = BoundedPacket(packet.EVENT, data=[event, data]).encode()
    return len(encoded.encode()) + 1


def test_runner_client_uses_the_shared_limit_both_ways(tmp_path) -> None:
    """Inbound aiohttp limit and outbound packet guard share one value."""
    assert SOCKETIO_MAX_FRAME_BYTES == 16 * 1024 * 1024
    settings = RunnerSettings(state_dir=str(tmp_path))
    service = WorkspaceService(SimpleNamespace(), settings)
    sio = RunnerApplication(service, settings).interface._sio
    assert sio.packet_class is BoundedPacket
    options = sio.eio.websocket_extra_options
    assert options["max_msg_size"] == SOCKETIO_MAX_FRAME_BYTES


def test_runner_client_refuses_oversized_messages() -> None:
    """An oversized emit fails locally instead of closing the connection."""
    assert _frame_bytes({"data": "a" * 1024}) < 2048
    with pytest.raises(ValueError, match="exceeds the 16777216 byte frame limit"):
        _frame_bytes({"data": "a" * SOCKETIO_MAX_FRAME_BYTES})
    # JSON escapes count: 3 MiB of control characters become 18 MiB.
    with pytest.raises(ValueError, match="frame limit"):
        _frame_bytes({"data": "\x01" * (3 * 1024 * 1024)})
    with pytest.raises(ValueError, match="frame limit"):
        BoundedPacket(
            packet.EVENT, data=["event", b"x" * SOCKETIO_MAX_FRAME_BYTES]
        ).encode()


async def test_largest_file_read_reply_is_chunked_below_the_limit() -> None:
    """``harness:read_file`` of the largest allowed read never sends a big frame."""
    raw = FILE_READ_ABSOLUTE_MAX_SIZE // 8  # 12.5 MiB keeps the test fast
    content = base64.b64encode(b"\xff" * raw).decode()
    sizes: list[int] = []
    events: list[str] = []

    async def emit(event: str, data: dict) -> None:
        events.append(event)
        sizes.append(_frame_bytes(data, event))

    await emit_chunked_result(
        emit,
        chunk_event="harness:read_file_chunk",
        result_event="harness:read_file_result",
        base={"workspace_id": "w", "request_id": "r", "path": "/x", "size": raw},
        content=content,
    )

    assert events[-1] == "harness:read_file_result"
    assert len(events) == len(content) // CHUNK_B64_SIZE + 2
    assert max(sizes) < CHUNK_B64_SIZE + 4096


def test_bounded_replies_fit_one_frame_in_the_worst_case() -> None:
    """Exec output and desktop frames at their caps still encode."""
    worst = "\x01" * HARNESS_STREAM_LIMIT  # six bytes per byte once escaped
    assert (
        _frame_bytes(
            {"request_id": "r", "exit_code": 0, "stdout": worst, "stderr": worst}
        )
        <= SOCKETIO_MAX_FRAME_BYTES
    )
    frame = base64.b64encode(b"\x00" * MAX_RAW_BYTES_PER_FRAME).decode()
    assert (
        _frame_bytes({"tunnel_id": "t" * 64, "data": frame, "encoding": "base64"})
        <= SOCKETIO_MAX_FRAME_BYTES
    )
