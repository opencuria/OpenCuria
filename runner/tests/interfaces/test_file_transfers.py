"""Tests for chunked base64 harness reads/writes (runner side, fakes only)."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import tempfile
import time
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import structlog.testing
from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.file_transfers import (
    CHUNK_B64_SIZE,
    MAX_UPLOAD_CHUNKS_PER_TRANSFER,
    normalize_base64,
    should_chunk,
    split_base64_chunks,
)
from src.interfaces.websocket.interface import WebSocketInterface
from src.runtime.base import GuestCommand
from tests.support.interface import make_interface
from tests.support.runtime import FakeRuntime

_SMALL_JSON = 64 * 1024
_HALF_MIB_JSON = 512 * 1024


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


class FakeChunkService:
    """Minimal fake WorkspaceService for chunked-transfer handler tests."""

    def __init__(self, *, read_content: str = "aGk=") -> None:
        self.read_content = read_content
        self.read_calls: list[tuple[object, str, int | None]] = []
        self.write_calls: list[dict[str, object]] = []

        # Step 4: websocket files/harness handlers call ``service.files``
        # directly. Mirror that surface so handler tests exercise the same
        # path; the underlying impls stay directly awaitable.
        self.files = self._FakeFiles(self)
        self.harness = SimpleNamespace(cancel_command=AsyncMock())
        self.terminal_manager = SimpleNamespace(hold_output=Mock())

    class _FakeFiles:
        def __init__(self, outer) -> None:
            self._outer = outer

        async def read_file(
            self, workspace_id, path, max_size=None, *, allow_external=False
        ):
            return await self._outer._read_file_impl(
                workspace_id, path, max_size=max_size
            )

        async def write_file_content(
            self, workspace_id, path, content_b64, mode=0o644, *, allow_external=False
        ):
            return await self._outer._write_file_content_impl(
                workspace_id, path, content_b64, mode=mode
            )

    async def _read_file_impl(self, workspace_id, path, max_size=None):
        self.read_calls.append((workspace_id, path, max_size))
        return {
            "content": self.read_content,
            "size": len(self.read_content),
            "truncated": False,
            "mime_type": "text/plain",
        }

    async def _write_file_content_impl(
        self, workspace_id, path, content_b64, mode=0o644
    ):
        self.write_calls.append(
            {
                "workspace_id": workspace_id,
                "path": path,
                "content_b64": content_b64,
                "mode": mode,
            }
        )


def _interface(service) -> WebSocketInterface:
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    interface._sio.emit = AsyncMock()
    return interface


def _payload(
    workspace_id: uuid.UUID, request_id: str, **extra: object
) -> dict[str, object]:
    return {"workspace_id": str(workspace_id), "request_id": request_id, **extra}


def _emit_mock(interface: WebSocketInterface) -> AsyncMock:
    """The mock :func:`_interface` put in place of the socket's emit."""
    emit = interface._sio.emit
    assert isinstance(emit, AsyncMock)
    return emit


def _emits(interface: WebSocketInterface) -> list[tuple[str, dict[str, Any]]]:
    return [(c.args[0], c.args[1]) for c in _emit_mock(interface).await_args_list]


def _emits_of(interface: WebSocketInterface, event: str) -> list[dict[str, Any]]:
    return [p for name, p in _emits(interface) if name == event]


async def _write(interface: WebSocketInterface, payload: dict[str, object]) -> str:
    """Send a whole upload of two chunks like the backend; return its content."""
    handlers = interface._sio.handlers["/"]
    await handlers["harness:write_file_start"]({**payload, "total_chunks": 2})
    for index, content in enumerate(("QUJD", "REVG")):
        await handlers["harness:write_file_chunk"](
            {**payload, "index": index, "total_chunks": 2, "content": content}
        )
    await handlers["harness:write_file_finish"](payload)
    return "QUJDREVG"


# ---------------------------------------------------------------------------
# chunking unit tests
# ---------------------------------------------------------------------------


def test_normalize_base64_strips_whitespace() -> None:
    assert normalize_base64("QU JD\nRE\tVG\r\n R0hJ") == "QUJDREVGR0hJ"
    assert normalize_base64("  \n\t ") == ""
    assert normalize_base64("") == ""


def test_split_base64_chunks_shape_and_roundtrip() -> None:
    raw = "QUJD" * 70_000  # 280000 chars, spans more than one chunk
    noisy = "\n".join(raw[i : i + 60] for i in range(0, len(raw), 60))
    chunks = split_base64_chunks(noisy)
    assert len(chunks) >= 2
    assert all(len(c) <= CHUNK_B64_SIZE for c in chunks)
    assert all(len(c) % 4 == 0 for c in chunks[:-1])
    assert "".join(chunks) == normalize_base64(noisy) == raw


def test_split_base64_chunks_edge_cases() -> None:
    assert split_base64_chunks("") == []
    assert split_base64_chunks("  \n\t") == []
    with pytest.raises(ValueError, match="chunk size must be positive"):
        split_base64_chunks("QUJD", size=0)
    with pytest.raises(ValueError, match="chunk size must be positive"):
        split_base64_chunks("QUJD", size=-8)


def test_100mib_read_fits_read_cap_but_not_upload_cap() -> None:
    raw_bytes = 100 * 1024 * 1024
    total_chars = (raw_bytes + 2) // 3 * 4
    count = -(-total_chars // CHUNK_B64_SIZE)  # ceil without floats
    assert count == 534
    assert count > MAX_UPLOAD_CHUNKS_PER_TRANSFER  # 64-cap must not apply to reads
    assert count > 64


# ---------------------------------------------------------------------------
# handler contract: reads
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_harness_read_large_emits_ordered_chunks() -> None:
    big = "QUJD" * 75_000  # 300000 base64 chars
    service = FakeChunkService(read_content=big)
    interface = _interface(service)
    workspace_id = uuid.uuid4()
    await interface._sio.handlers["/"]["harness:read_file"](
        _payload(workspace_id, "hr-big", path="/workspace/a.txt")
    )
    chunks = _emits_of(interface, "harness:read_file_chunk")
    assert len(chunks) >= 2
    total = chunks[0]["total_chunks"]
    assert [p["index"] for p in chunks] == list(range(total))
    assert all(p["total_chunks"] == total for p in chunks)
    assert all(len(p["content"]) <= CHUNK_B64_SIZE for p in chunks)
    results = _emits_of(interface, "harness:read_file_result")
    assert len(results) == 1
    final = results[0]
    assert final["content"] == ""
    assert final["chunked"] is True
    assert final["total_chunks"] == total
    assert "".join(p["content"] for p in chunks) == normalize_base64(big)
    for _, payload in _emits(interface):
        assert len(json.dumps(payload)) < _HALF_MIB_JSON


# ---------------------------------------------------------------------------
# handler contract: chunked files upload
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# handler contract: chunked harness write
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["", "aGk=", "QUJDREVG"])
async def test_harness_write_out_of_order_happy(content: str) -> None:
    service = FakeChunkService()
    interface = _interface(service)
    workspace_id = uuid.uuid4()
    request_id, path = "w-happy", "/workspace/a.txt"
    handlers = interface._sio.handlers["/"]
    chunks = [content[i : i + 4] for i in range(0, len(content), 4)]
    total = len(chunks)
    await handlers["harness:write_file_start"](
        _payload(workspace_id, request_id, path=path, total_chunks=total)
    )
    for index in reversed(range(total)):
        await handlers["harness:write_file_chunk"](
            _payload(
                workspace_id,
                request_id,
                path=path,
                index=index,
                total_chunks=total,
                content=chunks[index],
            )
        )
    await handlers["harness:write_file_finish"](
        _payload(workspace_id, request_id, path=path)
    )
    assert len(service.write_calls) == 1
    assert service.write_calls[0]["content_b64"] == content
    results = _emits_of(interface, "harness:write_file_result")
    assert results
    assert results[-1].get("ok") is True
    await handlers["harness:write_file_finish"](
        _payload(workspace_id, request_id, path=path)
    )
    assert _emits_of(interface, "harness:write_file_result") == [results[-1]] * 2
    assert len(service.write_calls) == 1


@pytest.mark.asyncio
async def test_parts_of_an_upload_whose_start_got_lost_have_no_effect() -> None:
    """The backend sends the whole upload again; an error would end it."""
    service = FakeChunkService()
    interface = _interface(service)
    workspace_id = uuid.uuid4()
    await interface._sio.handlers["/"]["harness:write_file_chunk"](
        _payload(
            workspace_id,
            "w-ghost",
            path="/workspace/a.txt",
            index=0,
            total_chunks=1,
            content="QUJD",
        )
    )
    await interface._sio.handlers["/"]["harness:write_file_finish"](
        _payload(workspace_id, "w-ghost", path="/workspace/a.txt")
    )
    assert _emits(interface) == []
    assert service.write_calls == []
    content = await _write(interface, _payload(workspace_id, "w-ghost", path="/a"))
    assert [call["content_b64"] for call in service.write_calls] == [content]


@pytest.mark.asyncio
async def test_harness_write_cancel_is_scoped_to_workspace() -> None:
    service = FakeChunkService()
    interface = _interface(service)
    workspace_id = uuid.uuid4()
    handlers = interface._sio.handlers["/"]
    payload = _payload(workspace_id, "cancel", path="/workspace/a.txt")
    await handlers["harness:write_file_start"]({**payload, "total_chunks": 0})
    await handlers["harness:cancel"]({**payload, "workspace_id": str(uuid.uuid4())})
    await handlers["harness:write_file_finish"](payload)
    [written] = _emits_of(interface, "harness:write_file_result")
    assert written["ok"] is True
    cancelled = {**payload, "request_id": "cancelled"}
    await handlers["harness:write_file_start"]({**cancelled, "total_chunks": 0})
    await handlers["harness:cancel"](cancelled)
    await handlers["harness:write_file_finish"](cancelled)
    assert _emits_of(interface, "harness:write_file_result") == [written]
    assert len(service.write_calls) == 1


# ---------------------------------------------------------------------------
# malformed workspace/payload + small result payloads
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_harness_read_malformed_workspace_answers_small_error() -> None:
    service = FakeChunkService()
    interface = _interface(service)
    await interface._sio.handlers["/"]["harness:read_file"](
        {"workspace_id": "bad", "request_id": "hr-bad", "path": "/workspace/a.txt"}
    )
    results = _emits_of(interface, "harness:read_file_result")
    assert len(results) == 1
    assert results[0]["workspace_id"] == "bad"
    assert results[0].get("error")
    assert len(json.dumps(results[0])) < _SMALL_JSON
    assert service.read_calls == []


@pytest.mark.asyncio
async def test_harness_read_of_a_missing_file_answers_without_a_traceback() -> None:
    """Context file probes miss on every run; they must not log errors."""
    service = FakeChunkService()

    async def missing(workspace_id, path, max_size=None):
        raise FileNotFoundError(f"File not found: {path}")

    service._read_file_impl = missing
    interface = _interface(service)
    with structlog.testing.capture_logs() as logs:
        await interface._sio.handlers["/"]["harness:read_file"](
            {
                "workspace_id": str(uuid.uuid4()),
                "request_id": "hr-missing",
                "path": "/workspace/AGENTS.md",
            }
        )
    results = _emits_of(interface, "harness:read_file_result")
    assert results[0]["error"] == "File not found: /workspace/AGENTS.md"
    assert [entry["log_level"] for entry in logs] == ["debug"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["start", "chunk", "finish"])
async def test_harness_write_malformed_workspace_answers_small_error(
    stage: str,
) -> None:
    service = FakeChunkService()
    interface = _interface(service)
    handlers = interface._sio.handlers["/"]
    payload = {
        "workspace_id": "bad",
        "request_id": "w-bad",
        "path": "/workspace/a.txt",
        "index": 0,
        "total_chunks": 1,
        "content": "QUJD",
    }
    if stage != "start":
        await handlers["harness:write_file_start"](
            {**payload, "workspace_id": str(uuid.uuid4())}
        )
    await handlers[f"harness:write_file_{stage}"](payload)
    results = _emits_of(interface, "harness:write_file_result")
    assert len(results) == 1
    assert results[0]["workspace_id"] == "bad"
    assert results[0].get("error")
    assert len(json.dumps(results[0])) < _SMALL_JSON
    assert service.write_calls == []


# ---------------------------------------------------------------------------
# service exact-cap: upload_file / write_file_content reject before side
# effects (real WorkspaceService, fake runtime, monkeypatched small cap)
# ---------------------------------------------------------------------------


class _CapProbeRuntime(FakeRuntime):
    """Fake runtime recording mkdir/put_archive; realpath always succeeds."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.archives: list[tuple[str, str, bytes]] = []

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        argv = command.argv
        self.commands.append(list(argv))
        if argv[:2] == ["realpath", "-m"]:
            return 0, argv[2] + "\n"
        return 0, ""

    @override
    async def _extract_archive(self, instance_id: str, path: str, data: bytes) -> None:
        self.archives.append((instance_id, path, data))


def _cap_service(monkeypatch, cap_bytes: int):
    """Real WorkspaceService with FILE_UPLOAD_MAX_SIZE patched small."""
    import src.services.files as files_module
    from src.models import WorkspaceInfo
    from src.service import WorkspaceService

    monkeypatch.setattr(files_module, "FILE_UPLOAD_MAX_SIZE", cap_bytes)
    runtime = _CapProbeRuntime()
    service = WorkspaceService(
        runtime=runtime, settings=RunnerSettings(state_dir=tempfile.mkdtemp())
    )
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return service, runtime, workspace_id


def _raw_bytes(n: int) -> bytes:
    return bytes(i % 251 for i in range(n))


@pytest.mark.asyncio
async def test_write_file_content_invalid_base64_rejected_before_write(
    monkeypatch,
) -> None:
    service, runtime, workspace_id = _cap_service(monkeypatch, 16)
    with pytest.raises(ValueError, match="Invalid base64"):
        await service.files.write_file_content(
            workspace_id, "/workspace/a.txt", "!!!not-base64!!!"
        )
    assert runtime.archives == []


@pytest.mark.asyncio
async def test_write_file_content_decoded_oversize_rejected_before_write(
    monkeypatch,
) -> None:
    import base64

    service, runtime, workspace_id = _cap_service(monkeypatch, 16)
    oversize = base64.b64encode(_raw_bytes(17)).decode()
    with pytest.raises(ValueError, match="maximum size"):
        await service.files.write_file_content(
            workspace_id, "/workspace/a.txt", oversize
        )
    assert runtime.archives == []


@pytest.mark.asyncio
async def test_write_file_content_exact_cap_allowed(monkeypatch) -> None:
    import base64

    service, runtime, workspace_id = _cap_service(monkeypatch, 16)
    exact = base64.b64encode(_raw_bytes(16)).decode()
    await service.files.write_file_content(workspace_id, "/workspace/a.txt", exact)
    assert runtime.archives != []


def test_all_unicode_whitespace_matches_existing_wire_contract() -> None:
    """Include ASCII controls and every Unicode whitespace codepoint."""
    whitespace = "".join(
        character
        for character in map(chr, range(sys.maxunicode + 1))
        if re.fullmatch(r"\s", character)
    )
    assert normalize_base64(f"{whitespace}QU{whitespace}JD{whitespace}==") == "QUJD=="
    assert normalize_base64(whitespace) == ""


@pytest.mark.parametrize("invalid", ["!", "\x00", "ñ", "\u200b", "\ufeff", "\ud800"])
def test_non_whitespace_is_preserved_for_downstream_validation(invalid: str) -> None:
    assert normalize_base64(f" \nQUJD{invalid}REVG\t") == f"QUJD{invalid}REVG"


def test_mixed_payloads_match_whitespace_projection() -> None:
    """Changing normalization cannot accept, reject or alter encoded characters."""
    alphabet = "QUJDREVG+/=!?\x00\t\n\r\v\f\x1c\x85\u00a0\u2003\u2028\u200bñ"
    for seed in range(100):
        # Deterministic pseudo-random payloads: SHAKE-256 output bytes.
        stream = hashlib.shake_256(seed.to_bytes(2, "big")).digest(1000)
        payload = "".join(alphabet[byte % len(alphabet)] for byte in stream)
        assert normalize_base64(payload) == re.sub(r"\s+", "", payload)


@pytest.mark.parametrize("wrapped", [False, True])
def test_large_binary_transfer_preserves_bytes_and_chunk_boundaries(
    wrapped: bool,
) -> None:
    content = bytes(range(256)) * 8193
    encoded = base64.b64encode(content).decode()
    payload = (
        "\r\n".join(
            encoded[offset : offset + 76] for offset in range(0, len(encoded), 76)
        )
        if wrapped
        else encoded
    )
    normalized = normalize_base64(payload)
    chunks = split_base64_chunks(payload)
    assert normalized == encoded == "".join(chunks)
    assert all(len(chunk) == CHUNK_B64_SIZE for chunk in chunks[:-1])
    assert len(chunks[-1]) <= CHUNK_B64_SIZE
    assert base64.b64decode(normalized, validate=True) == content


@pytest.mark.parametrize("payload", ["", " \t\n", " QU JD\n", "Q U J D R A==\r\n"])
def test_chunk_threshold_uses_normalized_length(payload: str) -> None:
    assert should_chunk(payload, limit=4) == (len(re.sub(r"\s+", "", payload)) > 4)


PREFIXES = ("harness:write_file",)


Transfer = tuple[FakeChunkService, WebSocketInterface, str, dict[str, Any]]


@pytest.fixture(params=PREFIXES)
def transfer(request: pytest.FixtureRequest) -> Transfer:
    """Build one chunked write conversation."""
    service = FakeChunkService()
    interface = _interface(service)
    payload = _payload(
        uuid.uuid4(), "transfer", path="/workspace/a.txt", filename="a.txt"
    )
    return service, interface, request.param, payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("chunk", "error"),
    [
        ({"index": "bad"}, "index"),
        ({"index": -1}, "chunk index out of range"),
        ({"index": 1}, "chunk index out of range"),
        ({"total_chunks": 2}, "total_chunks mismatch for upload"),
        ({"content": " \n\t"}, "empty chunk 0"),
        ({"content": "A" * (CHUNK_B64_SIZE + 1)}, "chunk 0 too large"),
        ({"path": "/workspace/other"}, "path mismatch for upload"),
        ({"workspace_id": str(uuid.uuid4())}, "workspace mismatch for upload"),
    ],
)
async def test_invalid_chunk_drops_transfer(
    transfer: Transfer, chunk: dict[str, Any], error: str
) -> None:
    """Malformed chunks never reach files and cannot be finished afterward."""
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 1})
    await handlers[f"{prefix}_chunk"](
        {**payload, "index": 0, "total_chunks": 1, "content": "QUJD", **chunk}
    )
    # An index that is no integer is off the contract: refused on arrival,
    # the error names the field.
    assert error in _emits_of(interface, f"{prefix}_result")[-1]["error"]
    await handlers[f"{prefix}_finish"](payload)
    refused, repeated = _emits_of(interface, f"{prefix}_result")
    assert refused == repeated
    assert service.write_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("announced", "error"),
    [
        (None, "total_chunks"),
        ("bad", "total_chunks"),
        (2, "total_chunks mismatch for write"),
    ],
)
async def test_invalid_finish_count_drops_transfer(
    transfer: Transfer, announced: object, error: str
) -> None:
    """Null and unparsable counts are off the contract; a mismatch has its error."""
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 0})
    await handlers[f"{prefix}_finish"]({**payload, "total_chunks": announced})
    await handlers[f"{prefix}_finish"](payload)
    refused, repeated = _emits_of(interface, f"{prefix}_result")
    assert error in refused["error"]
    assert refused == repeated
    assert service.write_calls == []


@pytest.mark.asyncio
async def test_buffer_budget_counts_normalized_chunks(
    transfer: Transfer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The encoded budget includes slack and is shared by both upload kinds."""
    monkeypatch.setattr("src.interfaces.websocket.files.FILE_UPLOAD_MAX_SIZE", 3)
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 3})
    results: list[dict[str, Any]] = []
    for index in range(3):
        await handlers[f"{prefix}_chunk"](
            {**payload, "index": index, "total_chunks": 3, "content": " Q U J D\n"}
        )
        results = _emits_of(interface, f"{prefix}_result")
        if index < 2:
            assert results == []
    assert results[-1]["error"] == "Upload exceeds maximum size of 3 bytes"
    await handlers[f"{prefix}_finish"](payload)
    assert _emits_of(interface, f"{prefix}_result") == results * 2
    assert service.write_calls == []


@pytest.mark.asyncio
async def test_write_capacity_and_completion_releases_a_slot() -> None:
    """At most 16 writes buffer at once; completing one frees a slot."""
    service = FakeChunkService()
    interface = _interface(service)
    handlers = interface._sio.handlers["/"]
    payload = _payload(uuid.uuid4(), "", path="/workspace/a.txt", filename="a.txt")
    for index in range(16):
        await handlers["harness:write_file_start"](
            {**payload, "request_id": str(index), "total_chunks": 0}
        )
    assert _emit_mock(interface).await_count == 0
    await handlers["harness:write_file_start"](
        {**payload, "request_id": "overflow", "total_chunks": 0}
    )
    assert _emits_of(interface, "harness:write_file_result")[-1]["error"] == (
        "too many concurrent uploads"
    )
    await handlers["harness:write_file_finish"]({**payload, "request_id": "1"})
    await handlers["harness:write_file_start"](
        {**payload, "request_id": "next", "total_chunks": 0}
    )
    await handlers["harness:write_file_finish"]({**payload, "request_id": "next"})
    assert "error" not in _emits_of(interface, "harness:write_file_result")[-1]
    assert len(service.write_calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("age", "written"), [(120, 1), (120.001, 0)])
async def test_a_start_drops_uploads_that_began_over_120_seconds_ago(
    transfer: Transfer, monkeypatch: pytest.MonkeyPatch, age: float, written: int
) -> None:
    """An abandoned upload does not hold its slot for ever."""
    service, interface, prefix, payload = transfer
    # Use an exactly representable origin: adding 120 to an arbitrary float
    # can round the subtraction above the strict expiry boundary.
    now = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 0})
    now[0] += age
    other = {**payload, "request_id": "other"}
    await handlers[f"{prefix}_start"]({**other, "total_chunks": 0})
    await handlers[f"{prefix}_finish"](payload)
    assert len(service.write_calls) == written


@pytest.mark.asyncio
async def test_an_upload_cut_by_a_disconnect_is_sent_again(
    transfer: Transfer,
) -> None:
    """What arrives of it after the reconnect waits for a new start."""
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 0})
    await handlers["disconnect"]()
    await handlers[f"{prefix}_finish"](payload)
    assert _emits_of(interface, f"{prefix}_result") == []
    content = await _write(interface, payload)
    assert [call["content_b64"] for call in service.write_calls] == [content]


@pytest.mark.asyncio
async def test_an_upload_that_lost_a_part_waits_for_its_repetition(
    transfer: Transfer,
) -> None:
    """Redis between the backend processes may lose messages, too."""
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 2})
    await handlers[f"{prefix}_chunk"](
        {**payload, "index": 1, "total_chunks": 2, "content": "QUJD"}
    )
    await handlers[f"{prefix}_finish"](payload)
    assert _emits_of(interface, f"{prefix}_result") == []
    assert service.write_calls == []
    content = await _write(interface, payload)
    assert [call["content_b64"] for call in service.write_calls] == [content]


@pytest.mark.asyncio
async def test_a_repeated_start_begins_the_upload_anew(transfer: Transfer) -> None:
    """The backend repeats an upload as a whole when a part of it may be lost."""
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 2, "mode": 0o640})
    await handlers[f"{prefix}_chunk"](
        {**payload, "index": 0, "total_chunks": 2, "content": "QUJD"}
    )
    content = await _write(interface, {**payload, "mode": 0o640})
    [call] = service.write_calls
    assert (call["content_b64"], call["mode"]) == (content, 0o640)
    assert await _write(interface, payload)
    assert service.write_calls == [call]
    # Its reply was sent again instead, for the start and for the finish.
    assert len(_emits_of(interface, f"{prefix}_result")) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["workspace_id", "path"])
async def test_finish_keeps_namespace_specific_error_precedence(
    transfer: Transfer, field: str
) -> None:
    """Identity errors precede count errors."""
    service, interface, prefix, payload = transfer
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 0})
    invalid = {"workspace_id": str(uuid.uuid4()), "path": "/workspace/other"}
    await handlers[f"{prefix}_finish"](
        {**payload, field: invalid[field], "total_chunks": 2}
    )
    expected = (
        f"{'workspace' if field == 'workspace_id' else 'path'} mismatch for write"
    )
    assert _emits_of(interface, f"{prefix}_result")[-1]["error"] == expected
    assert service.write_calls == []


@pytest.mark.asyncio
async def test_finish_does_not_itself_trigger_lazy_expiry(
    transfer: Transfer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expiry is triggered by starts/chunks; a complete idle upload may finish."""
    service, interface, prefix, payload = transfer
    now = [time.monotonic()]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    handlers = interface._sio.handlers["/"]
    await handlers[f"{prefix}_start"]({**payload, "total_chunks": 0})
    now[0] += 121
    await handlers[f"{prefix}_finish"](payload)
    assert "error" not in _emits_of(interface, f"{prefix}_result")[-1]
    assert len(service.write_calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event", "chunk_event", "result_event"),
    [
        ("harness:read_file", "harness:read_file_chunk", "harness:read_file_result"),
    ],
)
@pytest.mark.parametrize("size", [0, CHUNK_B64_SIZE, CHUNK_B64_SIZE + 4])
async def test_reply_framing_at_chunk_threshold(
    event: str, chunk_event: str, result_event: str, size: int
) -> None:
    """Every reply kind normalizes content and shares the exact inline threshold."""
    content = "QUJD" * (size // 4)
    noisy = f" \n{content}\t "
    service = FakeChunkService(read_content=noisy)
    interface = _interface(service)
    payload = _payload(uuid.uuid4(), "reply", path="/workspace/a.txt")
    await interface._sio.handlers["/"][event](payload)
    chunks = _emits_of(interface, chunk_event)
    result = _emits_of(interface, result_event)
    assert len(result) == 1
    assert all(result[0][key] == value for key, value in payload.items())
    assert result[0]["size"] == len(noisy)
    if size <= CHUNK_B64_SIZE:
        assert chunks == []
        assert result[0]["content"] == content
        assert "chunked" not in result[0]
    else:
        assert [chunk["index"] for chunk in chunks] == [0, 1]
        assert all(chunk["total_chunks"] == 2 for chunk in chunks)
        assert "".join(chunk["content"] for chunk in chunks) == content
        assert result[0]["content"] == ""
        assert result[0]["chunked"] is True
        assert result[0]["total_chunks"] == 2
        assert _emit_mock(interface).await_args_list[-1].args[0] == result_event
