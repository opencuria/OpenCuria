"""Stream sessions: limits, parameter validation and byte transfer."""

from __future__ import annotations

import abc
import asyncio
import re
import uuid
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, TypedDict, TypeGuard

import structlog

from src.runtime.base import ProcessHandle, RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.json_values import is_dict
from src.services.capture_fence import CaptureFence
from src.services.workspace_targets import WorkspaceTargets

from .admission import OwnerLeases, StreamOwner
from .intents import StreamIntentRow, StreamIntentStore

logger = structlog.get_logger(__name__)


#: Max streams per workspace that run a guest process (stdio processes and TCP
#: relays): each holds a session of the guest's SSH server. Agents' MCP servers
#: and engines share them with the app gateway's relayed connections (the
#: backend keeps those to at most 10 per workspace).
STREAM_MAX_PER_WORKSPACE = 16
#: Max TCP connections per workspace that need no guest process.
STREAM_MAX_CONNECTIONS_PER_WORKSPACE = 64
#: Most raw bytes per stream read or write (one ACKed backend round trip).
STREAM_CHUNK_SIZE = 1024 * 1024
#: Seconds a close waits for an in-flight spawn to settle.
STREAM_SETTLE_TIMEOUT = 5.0
#: Env keys never forwarded into a stream process (shell/runtime hijack
#: surface).  Mirrors the backend harness guard.
STREAM_BLOCKED_ENV_PREFIXES = (
    "LD_",
    "PYTHON",
    "PATH",
    "HOME",
    "SHELL",
    "IFS",
    "ENV",
    "BASH_ENV",
)

STREAM_BLOCKED_ENV_EXACT = {
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "PATH",
    "PYTHONPATH",
    "PYTHONHOME",
    "HOME",
    "SHELL",
}
_ENV_MAX_ENTRIES = 64
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CONNECTION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class StreamArgumentError(ValueError):
    """A stream request field of the wrong JSON type."""


class StreamCloseResult(TypedDict):
    """Whether a close verified the end of the stream."""

    connection_id: str
    closed: bool


@dataclass
class StreamSession:
    """One generic bidirectional stream bound to a workspace."""

    connection_id: str
    workspace_id: uuid.UUID
    kind: Literal["process", "tcp"]
    handle: ProcessHandle | None
    runtime: RuntimeBackend
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: bool = False
    owner: StreamOwner | None = None
    spawn_settled: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Task[bool] | None = None
    #: A TCP connection the guest's SSH server holds, without a guest process.
    direct: bool = False


def _is_list(value: object) -> TypeGuard[list[object]]:
    """Whether *value* is a list; its items are still to be checked."""
    return isinstance(value, list)


def _env_entry(key: object, value: object) -> tuple[str, str]:
    """Validate one explicit stream env entry (name and value)."""
    if not isinstance(key, str) or not isinstance(value, str):
        raise StreamArgumentError("Invalid stream env entry")
    if len(key) > 128 or len(value) > 8192:
        raise ValueError("Invalid stream env entry")
    if "\x00" in key or "\x00" in value or "\n" in key:
        raise ValueError("Invalid stream env entry")
    upper = key.upper()
    if upper in STREAM_BLOCKED_ENV_EXACT or upper.startswith(
        STREAM_BLOCKED_ENV_PREFIXES
    ):
        raise ValueError(f"env var '{key}' is blocked for streams")
    if not _ENV_NAME_RE.fullmatch(key):
        raise ValueError(f"Invalid env var name: {key!r}")
    return key, value


class StreamSessions(abc.ABC):
    """Track stream sessions and move their bytes."""

    def __init__(
        self,
        targets: WorkspaceTargets,
        *,
        runtime: RuntimeBackend | None = None,
        state_dir: str | Path | None = None,
        lease_store: OwnerLeases | None = None,
        epoch: str | None = None,
    ) -> None:
        self.epoch = epoch
        self.lease_store = lease_store
        self.intent_store = StreamIntentStore(state_dir) if state_dir else None
        self.capture_fence: CaptureFence | None = None
        self._targets = targets
        # The runner's one runtime: closes inspect the instance a stream was
        # bound to even after the registry dropped the workspace.
        self._runtime = runtime
        self._streams: dict[str, StreamSession] = {}
        self._streams_guard = asyncio.Lock()
        self._settling: set[asyncio.Task[None]] = set()

    def _track(self, settle: Coroutine[object, object, None]) -> None:
        """Run *settle* in the background, holding a reference until it ends."""
        task = asyncio.create_task(settle)
        self._settling.add(task)
        task.add_done_callback(self._settling.discard)

    def _bound_runtime(self, workspace_id: uuid.UUID) -> RuntimeBackend:
        """Return the runtime a stream of *workspace_id* was started on."""
        if self._runtime is not None:
            return self._runtime
        return self._targets.get_runtime(workspace_id)

    def _intents(self) -> StreamIntentStore:
        """Return the durable intent store managed streams require."""
        if self.intent_store is None:
            raise RuntimeError(
                "Managed streams require durable lease and intent stores"
            )
        return self.intent_store

    @abc.abstractmethod
    async def stream_close(self, connection_id: str) -> StreamCloseResult:
        """Close a stream; managed failures remain durable and retryable."""

    @staticmethod
    def _sanitize_stream_connection_id(connection_id: str) -> str:
        """Validate a stream connection id (opaque, bounded, fail-closed)."""
        cleaned = (connection_id or "").strip()
        if (
            not cleaned
            or len(cleaned) > 128
            or "\x00" in cleaned
            or "\n" in cleaned
            or not _CONNECTION_ID_RE.fullmatch(cleaned)
        ):
            raise ValueError(f"Invalid connection_id: {connection_id!r}")
        return cleaned

    @staticmethod
    def _sanitize_stream_env(env: object) -> dict[str, str]:
        """Validate explicit stream env (least privilege: no credential sourcing).

        Only explicitly passed entries reach the child; persistent
        workspace credential files are never sourced for streams.
        """
        if not env:
            return {}
        if not is_dict(env) or len(env) > _ENV_MAX_ENTRIES:
            raise ValueError("Invalid stream env")
        return dict(_env_entry(key, value) for key, value in env.items())

    @staticmethod
    def _sanitize_stream_command(command: object) -> list[str]:
        """Validate a stream argv list (never shell-joined)."""
        if not _is_list(command) or not command:
            raise ValueError("command must be a non-empty argv list")
        if len(command) > 64:
            raise ValueError("command has too many args")
        argv: list[str] = []
        for part in command:
            if not isinstance(part, str) or not part or len(part) > 4096:
                raise ValueError("Invalid command argv entry")
            if "\x00" in part:
                raise ValueError("Invalid command argv entry")
            argv.append(part)
        return argv

    def _stream_count_for_workspace(
        self, workspace_id: uuid.UUID, *, direct: bool = False
    ) -> int:
        """Return the number of live streams bound to *workspace_id*.

        Counts those that run a guest process, or the *direct* connections.
        """
        return sum(
            1
            for session in self._streams.values()
            if session.workspace_id == workspace_id
            and session.direct is direct
            and not session.closed
        )

    def _require_capacity(self, workspace_id: uuid.UUID, *, direct: bool) -> None:
        """Refuse one more stream of its kind once the workspace has too many."""
        limit = (
            STREAM_MAX_CONNECTIONS_PER_WORKSPACE if direct else STREAM_MAX_PER_WORKSPACE
        )
        if self._stream_count_for_workspace(workspace_id, direct=direct) >= limit:
            raise ValueError("too many streams for workspace")

    def _live_stream(self, connection_id: str) -> tuple[StreamSession, ProcessHandle]:
        """Return a usable session and its process handle, or raise."""
        conn_id = self._sanitize_stream_connection_id(connection_id)
        session = self._streams.get(conn_id)
        if session is None or session.closed or session.handle is None:
            raise ValueError(f"Unknown stream: {conn_id!r}")
        return session, session.handle

    def get_stream(self, connection_id: str) -> StreamSession:
        """Return the live session for *connection_id* or raise.

        Sessions still reserving their spawn (``handle is None``) are
        not yet usable and report as unknown — callers retry after the
        start ACK instead of observing a half-open handle.

        Public (workspace-scoped callers such as the websocket layer use
        this instead of reaching into ``_streams``).
        """
        return self._live_stream(connection_id)[0]

    @live_interaction
    async def stream_read_once(
        self,
        connection_id: str,
        stream: str = "stdout",
        size: int = STREAM_CHUNK_SIZE,
    ) -> bytes:
        """Read one bounded chunk from one stream (``b""`` on EOF)."""
        session, handle = self._live_stream(connection_id)
        if stream not in ("stdout", "stderr"):
            raise ValueError(f"unknown stream: {stream!r}")
        data = await session.runtime.process_read(
            handle, stream, max(1, min(int(size), STREAM_CHUNK_SIZE))
        )
        return bytes(data)

    @live_interaction
    async def stream_write(self, connection_id: str, data: bytes) -> None:
        """Write bounded bytes to the stream stdin (per-connection locked)."""
        if not data:
            raise ValueError("data must be non-empty bytes")
        if len(data) > STREAM_CHUNK_SIZE:
            raise ValueError("stream write exceeds the chunk limit")
        session, handle = self._live_stream(connection_id)
        async with session.write_lock:
            await session.runtime.process_write(handle, bytes(data))

    @live_interaction
    async def stream_write_eof(self, connection_id: str) -> None:
        """Half-close the stream stdin (graceful EOF)."""
        session, handle = self._live_stream(connection_id)
        async with session.write_lock:
            await session.runtime.process_write_eof(handle)

    async def stream_wait(self, connection_id: str) -> int | None:
        """Wait for the stream process tree to exit; return exit code.

        Returns ``None`` when the SSH channel has no exit status. The websocket
        pump then omits ``exit_code``.
        """
        session, handle = self._live_stream(connection_id)
        code = await session.runtime.process_wait(handle)
        logger.info(
            "stream_wait_result",
            connection_id=connection_id,
            exit_code=code,
        )
        return code

    async def stream_record(self, connection_id: str) -> StreamIntentRow | None:
        """Return a persisted association including closing/closed tombstones."""
        if self.intent_store:
            return await self.intent_store.get(
                self._sanitize_stream_connection_id(connection_id)
            )
        return None
