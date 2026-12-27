"""Chunked harness file transfers: caps, assembly, and writes repeated whole."""

from __future__ import annotations

import asyncio
import base64
import math
from typing import Any

import pytest

from apps.harness.access import runner_files
from apps.harness.access.base import RunnerAccessorError
from apps.harness.access.runner_accessor import (
    RunnerWorkspaceAccessor,
    route_harness_file_chunk,
    route_harness_result,
)
from apps.runners.exceptions import RunnerOfflineError
from common.generated import realtime_runner
from common.generated.realtime_runner import FILE_CHUNK_B64_SIZE
from tests.apps.harness.support.resuming_runner import fast_reconnects
from tests.apps.harness.support.runner_transport import (
    FakeTransport,
    accessor_over,
    emitted_payload,
)
from tests.support.runner_links import RunnerRow

START, CHUNK, FINISH = (
    str(realtime_runner.HARNESS_WRITE_FILE_START),
    str(realtime_runner.HARNESS_WRITE_FILE_CHUNK),
    str(realtime_runner.HARNESS_WRITE_FILE_FINISH),
)
CONTENT = bytes(range(256)) * (2 * FILE_CHUNK_B64_SIZE // 256)


def test_largest_read_fits_the_chunk_and_buffer_caps() -> None:
    """A read of the contract's absolute cap fits the buffer and the slice cap."""
    encoded = 4 * math.ceil(runner_files.HARNESS_READ_MAX_BYTES / 3)
    assert encoded <= runner_files.HARNESS_READ_MAX_CHARS
    slices = math.ceil(encoded / FILE_CHUNK_B64_SIZE)
    assert slices <= realtime_runner.FILE_READ_MAX_CHUNKS


def _chunk_payloads(raw: bytes, total: int, request_id: str) -> list[dict[str, Any]]:
    """Split base64(raw) into *total* slices for read_chunk routing."""
    encoded = base64.b64encode(raw).decode("ascii")
    size = (len(encoded) + total - 1) // total
    slices = [encoded[i : i + size] for i in range(0, len(encoded), size)]
    while len(slices) < total:
        slices.append("QQ==")
    return [
        {
            "request_id": request_id,
            "workspace_id": "ws-1",
            "path": "/workspace/big.bin",
            "index": index,
            "total_chunks": total,
            "content": piece,
        }
        for index, piece in enumerate(slices[:total])
    ]


async def test_chunked_read_reassembles_out_of_order() -> None:
    """Three out-of-order read chunks plus a chunked final join in order."""
    transport = FakeTransport()
    raw = b"0123456789abcdef" * 64
    seen: dict[str, dict[str, Any]] = {}

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        seen["payload"] = payload
        rid = payload["request_id"]
        chunks = _chunk_payloads(raw, 3, rid)
        for chunk in (chunks[2], chunks[0], chunks[1]):
            assert route_harness_file_chunk(chunk) is True
            await asyncio.sleep(0)
        route_harness_result(
            {
                "request_id": rid,
                "workspace_id": "ws-1",
                "path": "/workspace/big.bin",
                "chunked": True,
                "total_chunks": 3,
                "size": len(raw),
                "mime_type": "application/octet-stream",
            }
        )

    transport.auto_reply = auto_reply
    accessor = accessor_over(transport)
    content = await accessor.read_file("/workspace/big.bin")
    assert content.content == raw
    assert content.size == len(raw)
    assert seen["payload"]["path"] == "/workspace/big.bin"


async def test_chunked_read_final_total_mismatch_raises() -> None:
    """Chunks pin total 3 but the final announces total 2 → mismatch error."""
    transport = FakeTransport()
    raw = b"0123456789abcdef" * 64

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        rid = payload["request_id"]
        for chunk in _chunk_payloads(raw, 3, rid):
            route_harness_file_chunk(chunk)
            await asyncio.sleep(0)
        route_harness_result(
            {
                "request_id": rid,
                "workspace_id": "ws-1",
                "path": "/workspace/big.bin",
                "chunked": True,
                "total_chunks": 2,
            }
        )

    transport.auto_reply = auto_reply
    with pytest.raises(RunnerAccessorError, match="mismatch"):
        await accessor_over(transport).read_file("/workspace/big.bin")


async def test_chunked_read_incomplete_transfer_raises() -> None:
    """Only 2 of 3 chunks arrive by the read timeout → incomplete error."""
    transport = FakeTransport()
    raw = b"0123456789abcdef" * 64

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        if event != "harness:read_file":
            return
        rid = payload["request_id"]
        for chunk in _chunk_payloads(raw, 3, rid)[:2]:
            route_harness_file_chunk(chunk)
            await asyncio.sleep(0)
        route_harness_result(
            {
                "request_id": rid,
                "workspace_id": "ws-1",
                "path": "/workspace/big.bin",
                "chunked": True,
                "total_chunks": 3,
            }
        )

    transport.auto_reply = auto_reply
    accessor = accessor_over(transport, default_timeout=0.05)
    with pytest.raises(
        RunnerAccessorError, match=r"incomplete transfer \(missing 1 of 3 chunks\)"
    ):
        await accessor.read_file("/workspace/big.bin")
    assert [event for event, _ in transport.emitted][-1] == "harness:cancel"
    assert accessor._pending == {}
    assert accessor._file_chunks == {}


def _chunked_final(rid: str, raw: bytes, total: int, **overrides) -> dict[str, Any]:
    return {
        "request_id": rid,
        "workspace_id": "ws-1",
        "path": "/workspace/big.bin",
        "chunked": True,
        "total_chunks": total,
        "size": len(raw),
        "mime_type": "application/octet-stream",
        **overrides,
    }


async def test_chunked_read_final_before_last_chunk_completes() -> None:
    """A final that overtakes the last chunk waits for it instead of failing."""
    transport = FakeTransport()
    raw = bytes(range(256)) * 40

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        rid = payload["request_id"]
        chunks = _chunk_payloads(raw, 10, rid)
        for chunk in chunks[:9]:
            assert route_harness_file_chunk(chunk) is True
        assert route_harness_result(_chunked_final(rid, raw, 10)) is True
        await asyncio.sleep(0)
        assert route_harness_file_chunk(chunks[9]) is True

    transport.auto_reply = auto_reply
    accessor = accessor_over(transport, default_timeout=2)
    content = await accessor.read_file("/workspace/big.bin")
    assert content.content == raw
    assert content.size == len(raw)
    assert accessor._pending == {}
    assert accessor._file_chunks == {}


async def test_chunked_read_counts_a_repeated_answer_once() -> None:
    """The answer of a repeated request adds nothing to the first one."""
    transport = FakeTransport()
    raw = bytes(range(256)) * 40

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        rid = payload["request_id"]
        chunks = _chunk_payloads(raw, 3, rid)
        for chunk in (*chunks[:2], *chunks[:2]):
            assert route_harness_file_chunk(chunk) is True
        for _ in range(2):
            assert route_harness_result(_chunked_final(rid, raw, 3)) is True
        assert route_harness_file_chunk(chunks[2]) is True

    transport.auto_reply = auto_reply
    content = await accessor_over(transport, default_timeout=2).read_file(
        "/workspace/big.bin"
    )
    assert content.content == raw


@pytest.mark.parametrize("changed", ["chunk", "final"])
async def test_chunked_read_rejects_answers_that_differ(changed: str) -> None:
    """Two readings of a file that changed in between are never mixed."""
    transport = FakeTransport()
    raw = b"0123456789abcdef" * 64

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        if event != "harness:read_file":
            return
        rid = payload["request_id"]
        first = _chunk_payloads(raw, 3, rid)[0]
        route_harness_file_chunk(first)
        route_harness_result(_chunked_final(rid, raw, 3))
        if changed == "chunk":
            route_harness_file_chunk({**first, "content": "b3RoZXI="})
        else:
            route_harness_result(_chunked_final(rid, raw, 3, size=len(raw) + 1))

    transport.auto_reply = auto_reply
    with pytest.raises(RunnerAccessorError, match="changed while it was read"):
        await accessor_over(transport, default_timeout=2).read_file(
            "/workspace/big.bin"
        )


async def test_chunked_read_bad_index_raises() -> None:
    """A chunk with an out-of-range index fails the pending read."""
    transport = FakeTransport()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        rid = payload["request_id"]
        assert (
            route_harness_file_chunk(
                {
                    "request_id": rid,
                    "workspace_id": "ws-1",
                    "path": "/workspace/big.bin",
                    "index": 9,
                    "total_chunks": 3,
                    "content": base64.b64encode(b"nope").decode(),
                }
            )
            is True
        )
        await asyncio.sleep(0)
        route_harness_result(
            {
                "request_id": rid,
                "workspace_id": "ws-1",
                "path": "/workspace/big.bin",
                "chunked": True,
                "total_chunks": 3,
            }
        )

    transport.auto_reply = auto_reply
    with pytest.raises(RunnerAccessorError):
        await accessor_over(transport).read_file("/workspace/big.bin")


async def test_chunked_read_chunk_workspace_mismatch_raises() -> None:
    """A chunk for another workspace fails the pending read."""
    transport = FakeTransport()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        rid = payload["request_id"]
        assert (
            route_harness_file_chunk(
                {
                    "request_id": rid,
                    "workspace_id": "ws-other",
                    "path": "/workspace/big.bin",
                    "index": 0,
                    "total_chunks": 3,
                    "content": base64.b64encode(b"nope").decode(),
                }
            )
            is True
        )
        await asyncio.sleep(0)
        route_harness_result(
            {
                "request_id": rid,
                "workspace_id": "ws-1",
                "path": "/workspace/big.bin",
                "chunked": True,
                "total_chunks": 3,
            }
        )

    transport.auto_reply = auto_reply
    with pytest.raises(RunnerAccessorError, match="workspace mismatch"):
        await accessor_over(transport).read_file("/workspace/big.bin")


async def test_read_file_small_inline_payload_needs_no_chunks() -> None:
    """Small inline finals (no chunked flag) still decode without chunks."""
    transport = FakeTransport()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        route_harness_result(
            {
                "request_id": payload["request_id"],
                "workspace_id": "ws-1",
                "path": "/workspace/a.txt",
                "content": base64.b64encode(b"hi").decode(),
                "size": 2,
                "truncated": False,
                "mime_type": "text/plain",
            }
        )

    transport.auto_reply = auto_reply
    content = await accessor_over(transport).read_file("/workspace/a.txt")
    assert content.content == b"hi"
    assert content.mime == "text/plain"


@pytest.mark.parametrize(
    ("size", "total"),
    [
        (0, 0),
        (2, 1),
        (FILE_CHUNK_B64_SIZE * 3 // 4, 1),
        (FILE_CHUNK_B64_SIZE * 3 // 4 + 1, 2),
    ],
)
async def test_write_event_sequence(size: int, total: int) -> None:
    """Empty, small and multi-chunk writes use the same bounded protocol."""
    transport = FakeTransport()
    content = bytes(i % 251 for i in range(size))

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        if event == "harness:write_file_finish":
            route_harness_result(
                {
                    "request_id": payload["request_id"],
                    "workspace_id": "ws-1",
                    "ok": True,
                }
            )

    transport.auto_reply = auto_reply
    await accessor_over(transport).write_file("/workspace/big.bin", content)

    events = [event for event, _ in transport.emitted]
    assert events[0] == "harness:write_file_start"
    assert events[-1] == "harness:write_file_finish"
    chunk_events = [event for event in events if event == "harness:write_file_chunk"]

    start_payload = emitted_payload(transport, "harness:write_file_start")
    assert start_payload["path"] == "/workspace/big.bin"
    assert start_payload["mode"] == 0o644
    assert start_payload["total_chunks"] == total
    assert len(chunk_events) == total
    assert len(events) == total + 2
    assert all(
        payload["request_id"] == start_payload["request_id"]
        for _, payload in transport.emitted
    )

    chunk_payloads = [
        payload
        for event, payload in transport.emitted
        if event == "harness:write_file_chunk"
    ]
    assert [p["index"] for p in chunk_payloads] == list(range(total))
    assert all(int(p["total_chunks"]) == total for p in chunk_payloads)
    assert all(
        len("".join(str(p["content"]).split())) <= FILE_CHUNK_B64_SIZE
        for p in chunk_payloads
    )
    joined = "".join(str(p["content"]) for p in chunk_payloads)
    assert base64.b64decode(joined) == content


async def test_write_file_exact_cap_allowed_plus_one_rejected() -> None:
    """Exactly 10 MiB passes the cap check; 10 MiB + 1 raises, no emit."""
    transport = FakeTransport()
    accessor = accessor_over(transport)

    async def auto_reply_ok(event: str, payload: dict[str, Any]) -> None:
        if event == "harness:write_file_finish":
            route_harness_result(
                {
                    "request_id": payload["request_id"],
                    "workspace_id": "ws-1",
                    "ok": True,
                }
            )

    transport.auto_reply = auto_reply_ok
    await accessor.write_file("/workspace/exact.bin", b"x" * (10 * 1024 * 1024))
    assert transport.emitted, "exact-cap write must emit"

    transport2 = FakeTransport()
    with pytest.raises(ValueError, match="maximum size"):
        await accessor_over(transport2).write_file(
            "/workspace/over.bin", b"x" * (10 * 1024 * 1024 + 1)
        )
    assert transport2.emitted == []


async def test_read_file_timeout_cancels_and_cleans_state() -> None:
    """A timed-out read emits harness:cancel and drops routing state."""
    transport = FakeTransport()
    accessor = accessor_over(transport, default_timeout=0.02)
    with pytest.raises(TimeoutError, match="timed out"):
        await accessor.read_file("/workspace/big.bin")
    events = [event for event, _ in transport.emitted]
    assert events[0] == "harness:read_file"
    assert events[-1] == "harness:cancel"
    assert accessor._pending == {}
    assert accessor._file_chunks == {}


async def test_read_file_rejects_invalid_path_before_emit() -> None:
    """Control characters are rejected before any socket event."""
    transport = FakeTransport()
    with pytest.raises(ValueError, match="Invalid path"):
        await accessor_over(transport).read_file("/etc/\x00passwd")
    assert transport.emitted == []


async def _read_with_final(
    final: dict[str, Any], *, max_size: int | None = None
) -> object:
    """Run read_file against a canned inline final; return FileContent."""
    transport = FakeTransport()

    async def auto_reply(event: str, payload: dict[str, Any]) -> None:
        route_harness_result({"request_id": payload["request_id"], **final})

    transport.auto_reply = auto_reply
    return await accessor_over(transport).read_file(
        "/workspace/a.txt", max_size=max_size
    )


async def test_read_file_rejects_invalid_base64() -> None:
    """Malformed base64 (validate=True) fails instead of decoding lossy."""
    with pytest.raises(RunnerAccessorError, match="invalid base64"):
        await _read_with_final(
            {
                "workspace_id": "ws-1",
                "content": "!!!not-base64!!!",
                "size": 4,
                "truncated": False,
            }
        )


async def test_read_file_rejects_size_mismatch() -> None:
    """Complete reads require decoded length == reported size."""
    with pytest.raises(RunnerAccessorError, match="size mismatch"):
        await _read_with_final(
            {
                "workspace_id": "ws-1",
                "content": base64.b64encode(b"hi").decode(),
                "size": 99,
                "truncated": False,
            }
        )


class WritingRunner(RunnerRow):
    """The runner side of ``harness:write_file_*``; single messages can be lost."""

    def __init__(self) -> None:
        super().__init__()
        self.link = self.links.link(self.read())
        self.parts: dict[str, dict[int, str]] = {}
        #: Every write that was applied: request id and content.
        self.written: list[tuple[str, bytes]] = []
        #: Numbers of the messages (from 1) that never arrive.
        self.lost: set[int] = set()
        #: Numbers of the messages after which the connection is gone.
        self.cut: set[int] = set()
        self.unanswered = self.total = 0
        self.received = 0

    def accessor(self, **options: Any) -> RunnerWorkspaceAccessor:
        """Return an accessor that reaches this runner over its link."""
        return RunnerWorkspaceAccessor(
            "ws-1", emit=self.emit, link=self.link, **options
        )

    async def emit(self, event: str, payload: dict[str, Any]) -> None:
        """Receive one message of a write."""
        if not self.read().is_online:
            raise RunnerOfflineError("runner")
        self.received += 1
        number, request_id = self.received, payload["request_id"]
        if number in self.lost:
            return
        if event == START:
            self.parts[request_id] = {}
        elif event == CHUNK and request_id in self.parts:
            self.parts[request_id][payload["index"]] = payload["content"]
            self.total = payload["total_chunks"]
        elif event == FINISH:
            self._finish(request_id)
        if number in self.cut:
            self.parts.clear()  # As the runner does with uploads of a connection.
            self.disconnect()
            asyncio.get_running_loop().call_later(0.05, self.connect)

    def _finish(self, request_id: str) -> None:
        parts = self.parts.pop(request_id, {})
        if len(parts) != self.total:
            self.unanswered += 1
            return
        encoded = "".join(parts[index] for index in sorted(parts))
        self.written.append((request_id, base64.b64decode(encoded)))
        route_harness_result(
            {"request_id": request_id, "workspace_id": "ws-1", "ok": True}
        )


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> WritingRunner:
    fast_reconnects(monkeypatch)
    return WritingRunner()


async def test_a_write_the_connection_cut_is_sent_again_completely(runner) -> None:
    runner.cut = {2}

    await asyncio.wait_for(runner.accessor().write_file("/workspace/f", CONTENT), 5)

    [(_, content)] = runner.written
    assert content == CONTENT


async def test_a_write_that_lost_a_part_on_the_way_is_sent_again_completely(
    runner, monkeypatch
) -> None:
    """For example in a Redis restart, while the runner stays connected."""
    monkeypatch.setattr(runner_files, "_WRITE_PATIENCE", 0.05)
    monkeypatch.setattr(runner_files, "_CHUNK_PATIENCE", 0.0)
    runner.lost = {2}

    await asyncio.wait_for(runner.accessor().write_file("/workspace/f", CONTENT), 5)

    assert runner.unanswered == 1
    [(_, content)] = runner.written
    assert content == CONTENT


async def test_a_write_nobody_answers_ends_at_its_own_deadline(
    runner, monkeypatch
) -> None:
    monkeypatch.setattr(runner_files, "_WRITE_PATIENCE", 0.05)
    monkeypatch.setattr(runner_files, "_CHUNK_PATIENCE", 0.0)
    runner.lost = set(range(1, 1000))
    accessor = runner.accessor(default_timeout=0.3)

    with pytest.raises(TimeoutError, match="file write timed out"):
        await accessor.write_file("/workspace/f", CONTENT)

    assert runner.received > 4  # Sent more than once meanwhile.
    assert runner.written == []
