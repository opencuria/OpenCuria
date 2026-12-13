"""Symlink-safe, bounded file reads over the existing workspace byte stream."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import os
from collections.abc import Awaitable
from typing import Protocol

import structlog
from typing_extensions import TypeIs

from common.exceptions import ServiceError

from .file_types import FileContent, guess_mime_type
from .process_launch import ProcessStreamLaunch

log = structlog.get_logger(__name__)

SAFE_MEDIA_READ_DEFAULT_MAX_SIZE = 10 * 1024 * 1024
SAFE_MEDIA_READ_TIMEOUT = 20.0
SAFE_MEDIA_READ_CLOSE_TIMEOUT = 2.0


class SafeFileReadError(RuntimeError):
    """A safe media read failed (messages intentionally omit paths/details)."""


class ReaderStream(Protocol):
    """The byte stream of the isolated reader process."""

    async def send_eof(self) -> None:
        """Half-close the reader's stdin."""
        ...

    async def receive(self) -> bytes:
        """Return the next stdout chunk; ``b""`` marks EOF."""
        ...

    async def wait_closed(self) -> int | None:
        """Wait for the reader to exit; return its exit code if known."""
        ...

    async def aclose(self) -> None:
        """Close the stream."""
        ...


class ProcessOpener(Protocol):
    """A workspace accessor able to open process streams."""

    def open_process(self, launch: ProcessStreamLaunch) -> Awaitable[ReaderStream]:
        """Open a process stream in the workspace."""
        ...


#: Failures of the read path, including the accessor's service errors (an
#: offline runner, a missing workspace). Callers see one generic error: never
#: paths, command output, OS errors or tracebacks.
_READ_ERRORS = (ServiceError, RuntimeError, OSError, ValueError, TypeError)


# This script runs inside the workspace through open_process. It opens every
# component from / using dir_fd + O_NOFOLLOW, so neither directory nor leaf
# symlinks can redirect the read. Only bounded bytes are ever encoded/emitted.
_SAFE_READ_SCRIPT = r"""import base64, json, os, stat, sys


def emit(value):
    line = json.dumps(value, separators=(",", ":")) + "\n"
    sys.stdout.buffer.write(line.encode("ascii"))
    sys.stdout.buffer.flush()


def fail():
    emit({"ok": False, "error": "Unable to read file"})
    raise SystemExit(1)


fds = []
try:
    if len(sys.argv) != 4:
        fail()
    root, path, raw_limit = sys.argv[1:]
    limit = int(raw_limit)
    if (not root.startswith("/") or os.path.normpath(root) != root
            or not path.startswith("/") or os.path.normpath(path) != path
            or path == root or not path.startswith(root.rstrip("/") + "/")
            or limit < 0):
        fail()
    parts = path.lstrip("/").split("/")
    if any(part in ("", ".", "..") for part in parts):
        fail()
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory:
        fail()
    current = os.open("/", os.O_RDONLY | directory | nofollow)
    fds.append(current)
    for component in parts[:-1]:
        current = os.open(component, os.O_RDONLY | directory | nofollow,
                           dir_fd=current)
        fds.append(current)
    leaf = os.open(
        parts[-1], os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0),
        dir_fd=current)

    fds.append(leaf)
    if not stat.S_ISREG(os.fstat(leaf).st_mode):
        fail()
    data = bytearray()
    while len(data) < limit + 1:
        block = os.read(leaf, min(65536, limit + 1 - len(data)))
        if not block:
            break
        data.extend(block)
    size = max(os.fstat(leaf).st_size, len(data))
    truncated = len(data) > limit or size > limit
    payload = bytes(data[:limit])
    emit({"ok": True, "content": base64.b64encode(payload).decode("ascii"),
          "size": size, "truncated": truncated})
except SystemExit:
    raise
except BaseException:
    fail()
finally:
    for fd in reversed(fds):
        try:
            os.close(fd)
        except OSError:
            pass
"""


def _validated_path(path: str, root: str) -> str:
    """Return a normalized absolute path strictly below *root*."""
    if not root or "\x00" in root:
        raise ValueError("invalid root")
    normalized_root = os.path.normpath(root)
    if not os.path.isabs(root) or normalized_root != root:
        raise ValueError("invalid root")
    if not path or "\x00" in path or "\n" in path:
        raise ValueError("invalid path")
    if os.path.isabs(path):
        normalized_path = os.path.normpath(path)
        if normalized_path != path:
            raise ValueError("invalid path")
    else:
        if os.path.normpath(path) != path:
            raise ValueError("invalid path")
        normalized_path = os.path.join(root, path)
    root_prefix = root.rstrip("/") + "/"
    if normalized_path == root or not normalized_path.startswith(root_prefix):
        raise ValueError("invalid path")
    if any(part in ("", ".", "..") for part in normalized_path.lstrip("/").split("/")):
        raise ValueError("invalid path")
    return normalized_path


def _validated_limit(max_size: int | None) -> int:
    if max_size is None:
        return SAFE_MEDIA_READ_DEFAULT_MAX_SIZE
    if (
        isinstance(max_size, bool)
        or not 0 <= max_size <= SAFE_MEDIA_READ_DEFAULT_MAX_SIZE
    ):
        raise ValueError("invalid size")
    return max_size


async def _finish_close(task: asyncio.Task[None]) -> None:
    """Wait (bounded) for a close task; cancel it when it hangs."""
    done, _ = await asyncio.wait({task}, timeout=SAFE_MEDIA_READ_CLOSE_TIMEOUT)
    if not done:
        task.cancel()
    elif not task.cancelled() and task.exception() is not None:
        log.info(
            "safe_file_read_close_failed", exc_info=task.exception(), secret_safe=True
        )


async def _close_stream(stream: ReaderStream) -> None:
    """Attempt bounded remote cleanup, including when the caller is cancelled."""
    task = asyncio.create_task(stream.aclose())
    try:
        await _finish_close(task)
    except asyncio.CancelledError:
        # Keep cleanup alive across a caller cancellation, but never leave a
        # close task hanging indefinitely.
        try:
            await _finish_close(task)
        finally:
            task.cancel()
        raise


async def _read_stream(
    accessor: ProcessOpener, root: str, path: str, limit: int, deadline: float
) -> bytes:
    """Open the isolated reader process, drain its bounded JSON result, close."""
    stream = await accessor.open_process(
        ProcessStreamLaunch(
            ["python3", "-u", "-c", _SAFE_READ_SCRIPT, root, path, str(limit)],
            workdir=root,
            env={},
            timeout=deadline,
        )
    )
    try:
        await stream.send_eof()
        maximum_output = (limit + 1) * 4 // 3 + 4096
        output = bytearray()
        while True:
            chunk = await stream.receive()
            if not chunk:
                break
            if len(output) + len(chunk) > maximum_output:
                raise SafeFileReadError("Safe file read failed")
            output.extend(chunk)
        exit_code = await stream.wait_closed()
        if exit_code != 0:
            raise SafeFileReadError("Safe file read failed")
        return bytes(output)
    finally:
        await _close_stream(stream)


def _consistent(length: int, *, size: int, truncated: bool, limit: int) -> bool:
    """Whether decoded content agrees with the reported size and the limit."""
    if size < 0 or length > limit or size < length:
        return False
    if truncated:
        return not (length == 0 and size == 0)
    return size == length


def _is_object(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _reader_result(raw: bytes, limit: int, path: str) -> FileContent:
    """Validate the reader's JSON result; any inconsistency fails closed."""
    result: object = json.loads(raw.decode("ascii"))
    if not _is_object(result) or result.get("ok") is not True:
        raise SafeFileReadError("Safe file read failed")
    encoded = result.get("content")
    size = result.get("size")
    truncated = result.get("truncated")
    if (
        not isinstance(encoded, str)
        or isinstance(size, bool)
        or not isinstance(size, int)
        or not isinstance(truncated, bool)
    ):
        raise SafeFileReadError("Safe file read failed")
    content = base64.b64decode(encoded, validate=True)
    if not _consistent(len(content), size=size, truncated=truncated, limit=limit):
        raise SafeFileReadError("Safe file read failed")
    return FileContent(
        content=content, size=size, truncated=truncated, mime=guess_mime_type(path)
    )


async def read_file_no_follow(
    accessor: ProcessOpener,
    path: str,
    max_size: int | None = None,
    *,
    root: str = "/workspace",
    deadline: float = SAFE_MEDIA_READ_TIMEOUT,
) -> FileContent:
    """Read a normalized regular file below root without following symlinks.

    ``root`` is injectable for tests; production callers use ``/workspace``.
    The data plane uses ``open_process`` (not the JSON file RPC), with a total
    bounded read *deadline* in seconds and raw binary payload encoded only on
    process stdout.
    """
    try:
        normalized_path = _validated_path(path, root)
        limit = _validated_limit(max_size)
    except (TypeError, ValueError):
        raise SafeFileReadError("Safe file read failed") from None
    if isinstance(deadline, bool) or not math.isfinite(deadline) or deadline <= 0:
        raise SafeFileReadError("Safe file read failed")
    try:
        raw = await asyncio.wait_for(
            _read_stream(accessor, root, normalized_path, limit, float(deadline)),
            timeout=float(deadline),
        )
        return _reader_result(raw, limit, normalized_path)
    except TimeoutError:
        raise SafeFileReadError("Safe file read timed out") from None
    except SafeFileReadError:
        raise
    except _READ_ERRORS:
        log.info("safe_file_read_failed", exc_info=True, secret_safe=True)
        raise SafeFileReadError("Safe file read failed") from None
