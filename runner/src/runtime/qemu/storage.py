"""Host storage: owner-only permissions, serialized mutations and digests.

Workspace disks, captured images, image caches and seed media hold tenant data
(credentials, SSH keys, repositories), so other local users must not read
them. Files are owner-only; backing images are read-only even for their owner.
While a domain runs, libvirt's dynamic ownership
hands each of its images (overlay, backing chain, seed ISO) to the QEMU user
and keeps the mode, so QEMU can still open them. Storage directories only let
others traverse to known names, which QEMU needs; nobody else can list them.
Mutations of one runtime's storage graph are serialized and drained on
cancellation.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import os
import stat
import tempfile
import threading
import weakref
from collections.abc import Callable, Coroutine
from functools import wraps
from pathlib import Path
from types import CoroutineType
from typing import Any, BinaryIO, Concatenate, ParamSpec, TypeVar

import structlog

_Params = ParamSpec("_Params")
_Result = TypeVar("_Result")
_Owner = TypeVar("_Owner")

#: The runtime and task holding a runtime's storage lock in this context.
_owner: contextvars.ContextVar[tuple[object, asyncio.Task[Any] | None] | None] = (
    contextvars.ContextVar("storage_owner", default=None)
)
#: (runtime, instance id) -> task holding that guest's lifecycle lock.
_workspace_owners: contextvars.ContextVar[
    dict[tuple[object, str], asyncio.Task[Any] | None] | None
] = contextvars.ContextVar("workspace_owners", default=None)
#: Locks per runtime, created on first use (runtimes in tests skip __init__).
_storage_locks: weakref.WeakKeyDictionary[object, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)
_workspace_locks: weakref.WeakKeyDictionary[object, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


async def _await_drained(task: asyncio.Task[_Result]) -> _Result:
    """Keep ownership until an issued effect settles, even after cancellation."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


def drain_cancellation(
    method: Callable[_Params, Coroutine[Any, Any, _Result]],
) -> Callable[_Params, CoroutineType[Any, Any, _Result]]:
    """Drain a long operation without holding the shared storage lock."""

    @wraps(method)
    async def wrapped(*args: _Params.args, **kwargs: _Params.kwargs) -> _Result:
        return await _await_drained(asyncio.create_task(method(*args, **kwargs)))

    return wrapped


class InspectionStoppedError(RuntimeError):
    """The runner stops and does not wait for the rest of an inspection."""


def sha256_digest(stream: BinaryIO, stopped: threading.Event | None = None) -> str:
    """Hash a binary stream with bounded memory on every supported Python.

    Raises ``InspectionStoppedError`` once *stopped* is set.
    """
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        if stopped is not None and stopped.is_set():
            raise InspectionStoppedError("The runner stops")
        digest.update(chunk)
    return digest.hexdigest()


def storage_mutation(
    method: Callable[Concatenate[_Owner, _Params], Coroutine[Any, Any, _Result]],
) -> Callable[Concatenate[_Owner, _Params], CoroutineType[Any, Any, _Result]]:
    """Hold the runtime lock until all effects finish, including SDK threads."""

    @wraps(method)
    async def wrapped(
        self: _Owner, *args: _Params.args, **kwargs: _Params.kwargs
    ) -> _Result:
        if _owner.get() == (self, asyncio.current_task()):
            return await method(self, *args, **kwargs)
        lock = _storage_locks.setdefault(self, asyncio.Lock())

        async def run() -> _Result:
            async with lock:
                token = _owner.set((self, asyncio.current_task()))
                try:
                    return await method(self, *args, **kwargs)
                finally:
                    _owner.reset(token)

        return await _await_drained(asyncio.create_task(run()))

    return wrapped


def workspace_mutation(
    method: Callable[Concatenate[_Owner, _Params], Coroutine[Any, Any, _Result]],
) -> Callable[Concatenate[_Owner, _Params], CoroutineType[Any, Any, _Result]]:
    """Serialize one guest's lifecycle while allowing unrelated guests to run.

    Keep the task identity in the context: a spawned child must acquire its
    own lock, rather than inheriting permission to mutate its parent's guest.
    """
    signature = inspect.signature(method)

    @wraps(method)
    async def wrapped(
        self: _Owner, *args: _Params.args, **kwargs: _Params.kwargs
    ) -> _Result:
        arguments = signature.bind(self, *args, **kwargs).arguments
        instance_id = arguments.get("instance_id", arguments.get("new_instance_id"))
        if instance_id is None:
            instance_id = arguments["config"].workspace_id
        key = (self, instance_id)
        if (_workspace_owners.get() or {}).get(key) is asyncio.current_task():
            return await method(self, *args, **kwargs)
        locks = _workspace_locks.setdefault(self, {})
        lock = locks.setdefault(instance_id, asyncio.Lock())

        async def run() -> _Result:
            async with lock:
                owners = {
                    **(_workspace_owners.get() or {}),
                    key: asyncio.current_task(),
                }
                token = _workspace_owners.set(owners)
                try:
                    return await method(self, *args, **kwargs)
                finally:
                    _workspace_owners.reset(token)

        return await _await_drained(asyncio.create_task(run()))

    return wrapped


logger = structlog.get_logger(__name__)

#: Workspace storage files: owner read/write only.
FILE_MODE = 0o600
#: Immutable backing images (publications, cloud image cache): owner read only.
#: libvirt hands a backing image to the QEMU user and keeps the mode, so every
#: QEMU process can read it but none can open it for writing.
IMAGE_FILE_MODE = 0o400
#: Storage directories: owner full access, others traverse without listing.
DIRECTORY_MODE = 0o711


def ensure_directory(path: Path) -> None:
    """Create *path* and missing parents as storage directories.

    Every directory created here and *path* itself get :data:`DIRECTORY_MODE`
    regardless of the process umask. Existing parents keep their mode.
    """
    missing: list[Path] = []
    current = path
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=DIRECTORY_MODE)
        except FileExistsError:
            continue
        directory.chmod(DIRECTORY_MODE)
    path.chmod(DIRECTORY_MODE)


def write_private_file(path: Path, text: str) -> None:
    """Replace *path* with *text* atomically, readable by its owner only.

    The text goes to a new temporary file in the same directory (created
    ``O_EXCL`` with mode 0600), is flushed to disk and renamed over *path*;
    then the directory entry is flushed. A failure before the rename leaves
    the previous file intact and no temporary file behind.
    """
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def restrict_tree(root: Path) -> int:
    """Remove group and other access below *root*; return changed entries.

    Files keep owner bits only. Directories keep only traversal for others,
    so QEMU can still reach images libvirt hands it. Symbolic links are
    neither followed nor changed. Entries the runner cannot change (for
    example on hosts where it does not run as root) are logged, not fatal.
    """
    changed = 0
    for directory, subdirectories, files in os.walk(root):
        for name, keep in [(n, 0o711) for n in subdirectories] + [
            (n, 0o700) for n in files
        ]:
            changed += _restrict(Path(directory, name), keep)
    return changed


def _restrict(path: Path, keep: int) -> int:
    """Clear permission bits outside *keep* on one regular file or directory."""
    try:
        info = path.lstat()
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            return 0
        mode = stat.S_IMODE(info.st_mode)
        if not mode & ~keep & 0o777:
            return 0
        path.chmod(mode & (keep | ~0o777))
    except FileNotFoundError:
        return 0
    except PermissionError:
        logger.warning("host_storage_permissions_not_restricted", path=str(path))
        return 0
    return 1
