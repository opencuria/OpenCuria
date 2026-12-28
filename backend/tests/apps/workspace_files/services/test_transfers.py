"""Path and name checks, refusals and bounded guest streams of file transfers."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from django.db import InterfaceError, OperationalError

from apps.harness.access.base import StreamClosedError, WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from apps.workspace_files.media_types import media_type
from apps.workspace_files.services import transfers
from apps.workspace_files.services.transfers import (
    FileAccessError,
    FileTransfer,
    GuestStreams,
    bounded_body,
    clean_filename,
    clean_workspace_path,
    collect,
    guest_error,
    map_access_errors,
    read_all,
)
from common.exceptions import ConflictError
from tests.support.rendered_logs import SECRET, rendered_logs


class ScriptedStream(WorkspaceByteStream):
    """A guest stream that answers with fixed chunks (or raises)."""

    def __init__(self, *chunks: bytes | BaseException) -> None:
        super().__init__("ws", uuid.uuid4().hex)
        self.chunks = list(chunks)
        self.closed = False

    async def receive(self) -> bytes:
        if not self.chunks:
            return b""
        chunk = self.chunks.pop(0)
        if isinstance(chunk, BaseException):
            raise chunk
        return chunk

    async def send(self, data: bytes) -> None:
        return None

    async def send_eof(self) -> None:
        return None

    async def aclose(self) -> None:
        self.closed = True

    async def wait_closed(self) -> int | None:
        return 0


class ScriptedAccessor:
    """Opens one prepared stream per call and records the launches."""

    def __init__(self, *streams: ScriptedStream | BaseException) -> None:
        self.streams = list(streams)
        self.launches: list[ProcessStreamLaunch] = []

    async def open_process(self, launch: ProcessStreamLaunch) -> WorkspaceByteStream:
        self.launches.append(launch)
        stream = self.streams.pop(0)
        if isinstance(stream, BaseException):
            raise stream
        return stream


class RecordingLifecycle:
    def __init__(self) -> None:
        self.touched: list[uuid.UUID] = []

    async def touch_workspace_activity(self, workspace_id: uuid.UUID) -> None:
        self.touched.append(workspace_id)


class FakeRunnerService:
    def __init__(self) -> None:
        self.workspace_lifecycle = RecordingLifecycle()


def streams_over(accessor: ScriptedAccessor | BaseException) -> GuestStreams:
    async def factory(_workspace_id: str) -> Any:
        if isinstance(accessor, BaseException):
            raise accessor
        return accessor

    runner = FakeRunnerService()

    def runner_service() -> Any:
        return runner

    return GuestStreams(accessor_factory=factory, runner_service=runner_service)


async def chunks_of(body: AsyncIterator[bytes]) -> list[bytes]:
    return [chunk async for chunk in body]


async def aiter_of(*chunks: bytes) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


# -- Paths and names ------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/workspace", "/workspace"),
        ("/workspace/", "/workspace"),
        ("/workspace/a/../b//c.txt", "/workspace/b/c.txt"),
        ("/workspace/./x", "/workspace/x"),
    ],
)
def test_workspace_paths_are_normalized(path, expected):
    assert clean_workspace_path(path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "",
        None,
        7,
        "/workspace/a\x00b",
        "/workspace/a\nb",
        "/workspace/a\\b",
        "/workspace" + "/a" * 2100,
        "/workspaces/a",
        "/workspace/../etc/passwd",
        "/etc/passwd",
        "workspace/a",
    ],
)
def test_paths_outside_the_workspace_or_malformed_are_refused(path):
    with pytest.raises(FileAccessError) as caught:
        clean_workspace_path(path)
    assert (caught.value.status, caught.value.code) == (400, "invalid_path")


@pytest.mark.parametrize("name", ["report.pdf", "a b.txt", ".env", "é" * 127])
def test_safe_file_names_pass(name):
    assert clean_filename(name) == name


@pytest.mark.parametrize(
    "name", ["", ".", "..", "a/b", "a\\b", "tab\tname", "del\x7f", "é" * 128, None]
)
def test_unsafe_file_names_are_refused(name):
    with pytest.raises(FileAccessError) as caught:
        clean_filename(name)
    assert caught.value.code == "invalid_filename"


# -- Refusals -------------------------------------------------------------


def test_access_errors_map_to_http_refusals():
    own = FileAccessError(418, "teapot", "Short and stout.")
    assert map_access_errors(own) is own
    fence = map_access_errors(ConflictError("Stopping.", code="workspace_stopping"))
    assert (fence.status, fence.code, fence.message, fence.retry_after) == (
        409,
        "workspace_stopping",
        "Stopping.",
        5,
    )
    missing = map_access_errors(WorkspaceNotFoundError("gone"))
    assert (missing.status, missing.code) == (404, "workspace_not_found")
    offline = map_access_errors(RunnerOfflineError("offline"))
    assert (offline.status, offline.code, offline.retry_after) == (
        503,
        "runner_offline",
        5,
    )
    other = map_access_errors(RuntimeError("socket closed"))
    assert (other.status, other.code, other.retry_after) == (
        503,
        "workspace_unavailable",
        5,
    )
    assert "socket closed" not in other.message


@pytest.mark.parametrize("problem", [OperationalError, InterfaceError])
def test_a_database_that_is_away_has_a_code_that_installed_apps_repeat(problem):
    away = map_access_errors(problem("server closed the connection unexpectedly"))
    assert (away.status, away.code, away.message, away.retry_after) == (
        503,
        "workspace_unavailable",
        "The database is not available. Try again.",
        5,
    )


def test_conflicts_without_a_code_are_plain_conflicts():
    assert map_access_errors(ConflictError("Busy.", code="")).code == "conflict"


@pytest.mark.parametrize(
    ("words", "status", "code"),
    [
        (["ERR", "missing"], 404, "file_not_found"),
        (["ERR", "outside"], 404, "file_not_found"),
        (["ERR", "directory"], 409, "is_directory"),
        (["ERR", "unwritable"], 403, "file_unwritable"),
        (["ERR", "no_ffmpeg"], 404, "no_thumbnail"),
        (["ERR", "something-new"], 503, "workspace_unavailable"),
        (["ERR"], 503, "workspace_unavailable"),
        (["OK", "missing"], 503, "workspace_unavailable"),
        ([], 503, "workspace_unavailable"),
    ],
)
def test_guest_error_lines_name_the_refusal(words, status, code):
    error = guest_error(words)
    assert (error.status, error.code) == (status, code)


def test_too_large_answers_carry_the_size_when_the_guest_names_it():
    sized = guest_error(["ERR", "too_large", "123456"])
    assert (sized.status, sized.code, sized.size) == (413, "file_too_large", 123456)
    assert "500 MB" in sized.message
    assert guest_error(["ERR", "too_large", "many"]).size is None
    assert guest_error(["ERR", "too_large"]).size is None


# -- Bounded bodies -------------------------------------------------------


async def test_bounded_body_yields_exactly_the_announced_bytes():
    stream = ScriptedStream(b"cdef", b"ghij-trailing")
    body = await chunks_of(bounded_body(stream, b"ab", 8))
    assert b"".join(body) == b"abcdefgh"


async def test_bounded_body_cuts_the_leftover_of_a_short_payload():
    stream = ScriptedStream(b"never read")
    assert await chunks_of(bounded_body(stream, b"abcdef", 3)) == [b"abc"]
    assert stream.chunks == [b"never read"]


async def test_bounded_body_fails_when_the_guest_sends_less():
    stream = ScriptedStream(b"cd")
    with pytest.raises(StreamClosedError, match="announced size"):
        await chunks_of(bounded_body(stream, b"ab", 10))


async def test_bounded_body_of_an_empty_file_reads_nothing():
    stream = ScriptedStream(b"x")
    assert await chunks_of(bounded_body(stream, b"", 0)) == []


async def test_collect_joins_a_body_up_to_its_limit():
    assert await collect(aiter_of(b"ab", b"cd"), limit=4) == b"abcd"
    with pytest.raises(FileAccessError) as caught:
        await collect(aiter_of(b"ab", b"cde"), limit=4)
    assert caught.value.code == "no_thumbnail"


async def test_read_all_stops_at_eof_a_closed_stream_or_the_limit():
    assert await read_all(ScriptedStream(b"OK 3\n", b"/workspace/a"), limit=100) == (
        b"OK 3\n/workspace/a"
    )
    closed = ScriptedStream(b"partial", StreamClosedError("gone"))
    assert await read_all(closed, limit=100) == b"partial"
    assert await read_all(ScriptedStream(b"abcdef", b"ghi"), limit=4) == b"abcd"


def test_transfer_length_counts_the_inclusive_window():
    media = media_type("a.txt")
    assert FileTransfer(200, media, "a.txt", first=10, last=19).length == 10
    assert FileTransfer(200, media, "a.txt").length == 0
    assert FileTransfer(304, media, "a.txt", first=5, last=2).length == 0


# -- Guest streams --------------------------------------------------------


async def test_open_with_header_splits_the_first_line():
    stream = ScriptedStream(b"OK 10 ", b"5 0 9\nbody")
    accessor = ScriptedAccessor(stream)
    answer = await streams_over(accessor).open_with_header("ws-1", ["cat"])
    assert answer.stream is stream
    assert answer.words == ["OK", "10", "5", "0", "9"]
    assert answer.leftover == b"body"
    assert accessor.launches[0].command == ["cat"]
    assert accessor.launches[0].timeout == transfers.STREAM_OPEN_TIMEOUT
    assert not stream.closed


async def test_a_guest_that_closes_before_its_header_is_unavailable():
    stream = ScriptedStream(b"OK 1", StreamClosedError("gone"))
    with pytest.raises(FileAccessError) as caught:
        await streams_over(ScriptedAccessor(stream)).open_with_header("ws", ["cat"])
    assert (caught.value.status, caught.value.code) == (503, "workspace_unavailable")
    assert stream.closed


async def test_an_endless_header_is_refused():
    stream = ScriptedStream(b"x" * 600)
    with pytest.raises(FileAccessError) as caught:
        await streams_over(ScriptedAccessor(stream)).open_with_header("ws", ["cat"])
    assert caught.value.code == "workspace_unavailable"
    assert stream.closed


async def test_a_header_cancelled_while_reading_closes_the_stream():
    stream = ScriptedStream(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await streams_over(ScriptedAccessor(stream)).open_with_header("ws", ["cat"])
    assert stream.closed


async def test_eof_before_a_newline_gives_the_partial_header():
    stream = ScriptedStream(b"ERR missing")
    answer = await streams_over(ScriptedAccessor(stream)).open_with_header("ws", [])
    assert answer.words == ["ERR", "missing"]
    assert answer.leftover == b""


async def test_refused_opens_map_to_http_refusals():
    offline = streams_over(ScriptedAccessor(RunnerOfflineError(f"offline {SECRET}")))
    with rendered_logs() as logs, pytest.raises(FileAccessError) as caught:
        await offline.open("ws", ["cat"])
    assert caught.value.code == "runner_offline"
    logs.assert_secret_safe("workspace_file_stream_refused", error="RunnerOfflineError")
    lookup = streams_over(WorkspaceNotFoundError("gone"))
    with pytest.raises(FileAccessError) as caught:
        await lookup.accessor("ws")
    assert caught.value.code == "workspace_not_found"


async def test_transfer_slots_are_bounded_per_workspace(monkeypatch):
    monkeypatch.setattr(transfers, "STREAMS_PER_WORKSPACE", 1)
    monkeypatch.setattr(transfers, "STREAM_WAIT_SECONDS", 0.05)
    streams = streams_over(ScriptedAccessor())
    workspace = str(uuid.uuid4())
    async with streams.transfer_slot(workspace):
        with pytest.raises(FileAccessError) as caught:
            async with streams.transfer_slot(workspace):
                pytest.fail("a second slot was granted")
        assert (caught.value.status, caught.value.code, caught.value.retry_after) == (
            503,
            "workspace_busy",
            2,
        )
        async with streams.transfer_slot(str(uuid.uuid4())):
            pass
    async with streams.transfer_slot(workspace):
        pass


async def test_transfer_slots_touch_activity_once_per_interval():
    streams = streams_over(ScriptedAccessor())
    lifecycle = streams._runner_service().workspace_lifecycle
    assert isinstance(lifecycle, RecordingLifecycle)
    workspace = uuid.uuid4()
    async with streams.transfer_slot(str(workspace)):
        await asyncio.sleep(0)
    async with streams.transfer_slot(str(workspace)):
        await asyncio.sleep(0)
    assert lifecycle.touched == [workspace]
