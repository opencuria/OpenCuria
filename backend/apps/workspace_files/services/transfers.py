"""File access errors, link values and bounded guest streams of workspace files."""

from __future__ import annotations

import asyncio
import contextlib
import posixpath
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import NamedTuple, Protocol
from urllib.parse import quote

import structlog

from apps.harness.access.base import ExecResult, StreamClosedError, WorkspaceByteStream
from apps.harness.access.process_launch import ProcessStreamLaunch
from apps.harness.access.runner_accessor import create_harness_accessor
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from apps.runners.services.composition import RunnerService, get_runner_service
from apps.workspace_files.media_types import MediaType
from apps.workspace_files.services import guest_scripts
from common.database_outages import AWAY_DETAIL, AWAY_RETRY_AFTER, DATABASE_AWAY
from common.exceptions import ConflictError

log = structlog.get_logger(__name__)

MEBIBYTE = 1024 * 1024
#: Largest file a client may open, download or upload.
FILE_TRANSFER_MAX_BYTES = 500 * MEBIBYTE
#: Concurrent transfers per workspace; more wait for a free slot.
STREAMS_PER_WORKSPACE = 4
STREAM_WAIT_SECONDS = 30.0
STREAM_OPEN_TIMEOUT = 20.0
#: Long transfers keep the workspace from being stopped as idle.
ACTIVITY_TOUCH_SECONDS = 60.0
FILENAME_MAX_BYTES = 255
_HEADER_MAX_BYTES = 512


class GuestAccessor(Protocol):
    """The guest commands file transfers run (a harness workspace accessor)."""

    def exec_wait(
        self, command: list[str], *, timeout: float | None = None
    ) -> Awaitable[ExecResult]:
        """Run *command* to completion and return its output."""
        ...

    def open_process(
        self, launch: ProcessStreamLaunch
    ) -> Awaitable[WorkspaceByteStream]:
        """Start ``launch.command`` with its stdio as a byte stream."""
        ...


AccessorFactory = Callable[[str], Awaitable[GuestAccessor]]
RunnerServiceFactory = Callable[[], RunnerService]


class FileAccessError(Exception):
    """A refused file request with its HTTP status and machine code."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retry_after: int | None = None,
        size: int | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after
        self.size = size


GUEST_ERRORS = {
    "missing": (404, "file_not_found", "The file does not exist."),
    "outside": (404, "file_not_found", "The file does not exist."),
    "unsupported": (415, "unsupported_file", "This file type cannot be transferred."),
    "unreadable": (403, "file_unreadable", "The file cannot be read."),
    "directory": (409, "is_directory", "The path is a directory."),
    "is_directory": (409, "is_directory", "A directory with this name exists."),
    "not_directory": (409, "not_directory", "The target is not a directory."),
    "unwritable": (403, "file_unwritable", "The file cannot be written."),
    "invalid": (400, "invalid_path", "The path is invalid."),
    "incomplete": (400, "upload_incomplete", "The upload ended early."),
    "archive_failed": (500, "archive_failed", "The folder could not be packed."),
    "undecodable": (404, "no_thumbnail", "No preview is available."),
    "no_ffmpeg": (404, "no_thumbnail", "No preview is available."),
    "unavailable": (503, "workspace_unavailable", "The workspace is unavailable."),
}


def too_large(size: int | None = None) -> FileAccessError:
    """Return the refusal of a file above :data:`FILE_TRANSFER_MAX_BYTES`."""
    return FileAccessError(
        413,
        "file_too_large",
        f"Files up to {FILE_TRANSFER_MAX_BYTES // MEBIBYTE} MB can be transferred.",
        size=size,
    )


def clean_workspace_path(path: object) -> str:
    """Return *path* normalized, or raise when it leaves ``/workspace``."""
    if (
        not isinstance(path, str)
        or not path
        or len(path) > 4096
        or any(char in path for char in "\x00\r\n\\")
    ):
        raise FileAccessError(400, "invalid_path", "The path is invalid.")
    normalized = posixpath.normpath(path)
    if normalized != guest_scripts.WORKSPACE_ROOT and not normalized.startswith(
        guest_scripts.WORKSPACE_ROOT + "/"
    ):
        raise FileAccessError(400, "invalid_path", "Paths must be inside /workspace.")
    return normalized


def _is_safe_segment(name: str) -> bool:
    """Whether *name* is one path segment without separators or controls."""
    if name in ("", ".", "..") or "/" in name or "\\" in name:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        return False
    return len(name.encode("utf-8")) <= FILENAME_MAX_BYTES


def clean_filename(name: object) -> str:
    """Return *name* when it is one safe path segment."""
    if not isinstance(name, str) or not _is_safe_segment(name):
        raise FileAccessError(400, "invalid_filename", "The file name is invalid.")
    return name


@dataclass(frozen=True)
class FileLink:
    """Metadata and signed URLs of one requested path."""

    path: str
    name: str
    type: str = ""
    size: int = 0
    modified_at: int = 0
    kind: str = ""
    mime_type: str = ""
    content_url: str = ""
    download_url: str = ""
    thumbnail_url: str = ""
    #: Git object the link streams (Git index and commit sides only).
    object_id: str = ""
    error: str = ""


@dataclass(frozen=True)
class FileLinks:
    """Links for a batch of paths and their common expiry."""

    files: list[FileLink]
    expires_at: int


@dataclass(frozen=True)
class UploadLink:
    """Where a client sends the bytes of one file."""

    upload_url: str
    expires_at: int
    max_bytes: int


@dataclass(frozen=True)
class UploadResult:
    """The file an upload created."""

    path: str
    size: int


async def _noop() -> None:
    return None


@dataclass
class FileTransfer:
    """A streaming response: status, payload metadata and its body."""

    status: int
    media: MediaType
    filename: str
    size: int = 0
    first: int = 0
    last: int = -1
    etag: str = ""
    modified_at: int = 0
    ranged: bool = True
    body: AsyncIterator[bytes] | None = None
    close: Callable[[], Awaitable[None]] = field(default=_noop)

    @property
    def length(self) -> int:
        """Bytes in this response body."""
        return max(0, self.last - self.first + 1)


def _quote_path(value: str) -> str:
    return quote(value, safe="")


def content_url(token: str, filename: str, version: str) -> str:
    """Return the API-relative URL streaming the linked file."""
    return (
        f"/workspace-files/content/{token}/{_quote_path(filename or 'file')}"
        f"?v={version}"
    )


def thumbnail_url(token: str, version: str) -> str:
    """Return the API-relative URL of the linked file's blurred preview."""
    return f"/workspace-files/thumbnail/{token}?v={version}"


def upload_url(token: str) -> str:
    """Return the API-relative URL accepting one upload."""
    return f"/workspace-files/upload/{token}"


async def _default_accessor(workspace_id: str) -> GuestAccessor:
    return await create_harness_accessor(get_runner_service(), workspace_id)


def default_runner_service() -> RunnerService:
    """Return the process-wide runner service."""
    return get_runner_service()


def map_access_errors(exc: BaseException) -> FileAccessError:
    """Translate workspace lookups and runner state into HTTP refusals."""
    if isinstance(exc, FileAccessError):
        return exc
    # Before ConflictError: an offline runner is one of its subclasses.
    if isinstance(exc, RunnerOfflineError):
        return FileAccessError(
            503, "runner_offline", "The workspace's runner is offline.", retry_after=5
        )
    if isinstance(exc, ConflictError):
        # Lifecycle fences (stopping, capturing an image) refuse interactions.
        return FileAccessError(409, exc.code or "conflict", exc.message, retry_after=5)
    if isinstance(exc, WorkspaceNotFoundError):
        return FileAccessError(404, "workspace_not_found", "Workspace not found.")
    if isinstance(exc, DATABASE_AWAY):
        # Installed apps repeat an upload only after codes they know.
        return FileAccessError(
            503, "workspace_unavailable", AWAY_DETAIL, retry_after=AWAY_RETRY_AFTER
        )
    return FileAccessError(
        503,
        "workspace_unavailable",
        "The workspace is not running or does not answer.",
        retry_after=5,
    )


class GuestAnswer(NamedTuple):
    """An opened guest stream, its header line split in words, and the rest."""

    stream: WorkspaceByteStream
    words: list[str]
    leftover: bytes


class GuestStreams:
    """Open bounded guest process streams within per-workspace transfer slots."""

    def __init__(
        self,
        *,
        accessor_factory: AccessorFactory | None = None,
        runner_service: RunnerServiceFactory | None = None,
    ) -> None:
        self.accessor_factory = accessor_factory or _default_accessor
        self._runner_service = runner_service or default_runner_service
        self._budgets: dict[str, asyncio.Semaphore] = {}
        self._touched: dict[str, float] = {}

    async def accessor(self, workspace_id: str) -> GuestAccessor:
        """Return the harness accessor of a workspace, refusing like HTTP does."""
        try:
            return await self.accessor_factory(workspace_id)
        except Exception as exc:
            raise map_access_errors(exc) from exc

    @contextlib.asynccontextmanager
    async def transfer_slot(self, workspace_id: str) -> AsyncGenerator[None]:
        """Hold one of the workspace's transfer slots and count as activity."""
        budget = self._budgets.setdefault(
            workspace_id, asyncio.Semaphore(STREAMS_PER_WORKSPACE)
        )
        try:
            await asyncio.wait_for(budget.acquire(), STREAM_WAIT_SECONDS)
        except TimeoutError as exc:
            raise FileAccessError(
                503,
                "workspace_busy",
                "Too many transfers for this workspace; try again shortly.",
                retry_after=2,
            ) from exc
        toucher = asyncio.create_task(self._keep_active(workspace_id))
        try:
            yield
        finally:
            toucher.cancel()
            await asyncio.gather(toucher, return_exceptions=True)
            budget.release()

    async def _keep_active(self, workspace_id: str) -> None:
        """Touch workspace activity at most once per interval, however busy."""
        lifecycle = self._runner_service().workspace_lifecycle
        loop = asyncio.get_running_loop()
        while True:
            last = self._touched.get(workspace_id, float("-inf"))
            wait = last + ACTIVITY_TOUCH_SECONDS - loop.time()
            if wait <= 0:
                self._touched[workspace_id] = loop.time()
                with contextlib.suppress(Exception):
                    await lifecycle.touch_workspace_activity(uuid.UUID(workspace_id))
                wait = ACTIVITY_TOUCH_SECONDS
            await asyncio.sleep(wait)

    async def open(self, workspace_id: str, command: list[str]) -> WorkspaceByteStream:
        """Open *command* as a guest stream, refusing like HTTP does."""
        try:
            accessor = await self.accessor_factory(workspace_id)
            return await accessor.open_process(
                ProcessStreamLaunch(command, timeout=STREAM_OPEN_TIMEOUT)
            )
        except Exception as exc:
            log.info(
                "workspace_file_stream_refused",
                workspace_id=workspace_id,
                exc_info=True,
                secret_safe=True,
            )
            raise map_access_errors(exc) from exc

    async def open_with_header(
        self, workspace_id: str, command: list[str]
    ) -> GuestAnswer:
        """Open a guest stream and read its header line."""
        stream = await self.open(workspace_id, command)
        buffer = b""
        try:
            while b"\n" not in buffer:
                chunk = await stream.receive()
                if not chunk:
                    break
                buffer += chunk
                if len(buffer) > _HEADER_MAX_BYTES and b"\n" not in buffer:
                    raise ValueError("header too long")
        except (StreamClosedError, ValueError) as exc:
            await stream.aclose()
            raise FileAccessError(
                503, "workspace_unavailable", "The workspace did not answer."
            ) from exc
        except BaseException:
            await stream.aclose()
            raise
        header, _, leftover = buffer.partition(b"\n")
        return GuestAnswer(stream, header.decode("ascii", "replace").split(), leftover)


def chunk_size() -> int:
    """Return the largest piece one stream send carries."""
    return WorkspaceByteStream.MAX_CHUNK_SIZE


def guest_error(words: list[str]) -> FileAccessError:
    """Return the refusal a guest ``ERR <code>`` header line names."""
    if words[:2] == ["ERR", "too_large"]:
        size = int(words[2]) if len(words) > 2 and words[2].isdigit() else None
        return too_large(size)
    code = words[1] if len(words) > 1 and words[0] == "ERR" else "unavailable"
    status, machine, message = GUEST_ERRORS.get(code, GUEST_ERRORS["unavailable"])
    return FileAccessError(status, machine, message)


async def bounded_body(
    stream: WorkspaceByteStream, leftover: bytes, length: int
) -> AsyncIterator[bytes]:
    """Yield exactly *length* payload bytes; fail when the guest sends fewer."""
    remaining = length
    if leftover:
        piece = leftover[:remaining]
        remaining -= len(piece)
        if piece:
            yield piece
    while remaining > 0:
        chunk = await stream.receive()
        if not chunk:
            raise StreamClosedError("file ended before its announced size")
        piece = chunk[:remaining]
        remaining -= len(piece)
        yield piece


async def collect(body: AsyncIterator[bytes], limit: int) -> bytes:
    """Return the whole *body*, refusing a preview above *limit* bytes."""
    parts: list[bytes] = []
    total = 0
    async for chunk in body:
        total += len(chunk)
        if total > limit:
            raise FileAccessError(404, "no_thumbnail", "No preview is available.")
        parts.append(chunk)
    return b"".join(parts)


async def read_all(stream: WorkspaceByteStream, *, limit: int) -> bytes:
    """Return at most *limit* bytes the guest writes before it closes."""
    output = b""
    with contextlib.suppress(StreamClosedError):
        while len(output) <= limit:
            chunk = await stream.receive()
            if not chunk:
                break
            output += chunk
    return output[:limit]
