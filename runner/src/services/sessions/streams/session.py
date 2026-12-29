"""Stream sessions: limits, parameter validation and byte transfer."""

from __future__ import annotations

import abc
import asyncio
import re
import sqlite3
import uuid
from collections import OrderedDict
from collections.abc import Awaitable, Coroutine, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, TypedDict, TypeGuard

import structlog

from src.runtime.base import ProcessHandle, RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.json_values import is_dict
from src.runtime.managed_process import ProcessGoneError, ProcessOutput
from src.services.capture_fence import CaptureFence
from src.services.workspace_targets import WorkspaceTargets

from .admission import OwnerLeases, StreamOwner
from .intents import StreamIntentRow, StreamIntentStore

logger = structlog.get_logger(__name__)


#: Max streams per workspace that run a guest process (stdio processes and TCP
#: relays). Every chat has up to four: its engine and MCP servers, one of which stays
#: for a while. The relays of the app gateway (the backend keeps those to at most 10
#: per workspace) and guests without socket forwarding hold a session of the guest's
#: SSH server each, which has 64.
STREAM_MAX_PER_WORKSPACE = 48
#: Max TCP connections per workspace that need no guest process.
STREAM_MAX_CONNECTIONS_PER_WORKSPACE = 64
#: Most raw bytes per stream read or write (one ACKed backend round trip).
STREAM_CHUNK_SIZE = 1024 * 1024
#: Seconds a close or input waits for an in-flight spawn or adoption to settle.
STREAM_SETTLE_TIMEOUT = 5.0
#: Seconds managed input gets until the guest holds it.
_INPUT_TIMEOUT = 10.0
#: Streams without a durable intent whose end is remembered for a repeated start.
_REMEMBERED_ENDS = 1024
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


class StreamEndedError(ValueError):
    """The stream is over or not known here: a repeat changes nothing."""


class StreamPendingError(RuntimeError):
    """The stream cannot do that yet: a repeat may succeed."""


@dataclass(frozen=True)
class StreamEnd:
    """How a stream ended, as the backend is told."""

    connection_id: str
    workspace_id: uuid.UUID
    exit_code: int | None = None
    #: Why its output or result may be incomplete.
    error: str | None = None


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
    #: The start or adoption is over; without a handle it failed.
    spawn_settled: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Task[bool] | None = None
    #: A TCP connection the guest's SSH server holds, without a guest process.
    direct: bool = False
    #: Attaches to a process an earlier runner process started.
    adoption: asyncio.Task[None] | None = None
    #: Why the process cannot be followed any more.
    lost: str | None = None
    #: The backend was told that the stream goes on.
    confirmed: bool = False
    #: Bytes read per output, and the last input applied (without a broker).
    received: dict[str, int] = field(default_factory=dict[str, int])
    applied: int = 0
    writing: tuple[int, asyncio.Task[None]] | None = None
    input_ended: bool = False


async def _within(work: Awaitable[object], seconds: float, pending: str) -> None:
    """Wait for *work* so long; after that it is *pending*."""
    try:
        await asyncio.wait_for(work, seconds)
    except asyncio.TimeoutError as exc:
        raise StreamPendingError(pending) from exc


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
        self._ended: OrderedDict[str, StreamSession] = OrderedDict()
        self._streams_guard = asyncio.Lock()
        self._settling: set[asyncio.Task[None]] = set()
        #: The runner stops: what is managed goes on without it.
        self._detached = False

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

    async def _forget(self, sessions: Iterable[StreamSession]) -> None:
        """Drop the given sessions unless a newer one took their connection id."""
        async with self._streams_guard:
            for session in sessions:
                if self._streams.get(session.connection_id) is session:
                    del self._streams[session.connection_id]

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
            raise StreamEndedError(f"Unknown stream: {conn_id!r}")
        return session, session.handle

    async def _settled_stream(
        self, connection_id: str
    ) -> tuple[StreamSession, ProcessHandle]:
        """Like :meth:`_live_stream`, but wait for a start or adoption first."""
        conn_id = self._sanitize_stream_connection_id(connection_id)
        session = self._streams.get(conn_id)
        if session is not None and not session.closed:
            await _within(
                session.spawn_settled.wait(),
                STREAM_SETTLE_TIMEOUT,
                "The process cannot be reached for now",
            )
        if self._detached:
            raise StreamPendingError("The runner is stopping")
        return self._live_stream(conn_id)

    def find_stream(self, connection_id: str) -> StreamSession | None:
        """Return the session, also while it starts, is adopted or closes."""
        return self._streams.get(connection_id)

    @live_interaction
    async def stream_output(
        self,
        connection_id: str,
        stream: str = "stdout",
        size: int = STREAM_CHUNK_SIZE,
    ) -> ProcessOutput:
        """Read one bounded chunk of one output (without data: its end).

        Managed output is kept by the guest until :meth:`stream_ack`.
        """
        session, handle = self._live_stream(connection_id)
        if stream not in ("stdout", "stderr"):
            raise ValueError(f"unknown stream: {stream!r}")
        size = max(1, min(int(size), STREAM_CHUNK_SIZE))
        if session.owner is not None:
            return await session.runtime.process_output(handle, stream, size)
        data = await session.runtime.process_read(handle, stream, size)
        position = session.received.get(stream, 0)
        session.received[stream] = position + len(data)
        return ProcessOutput(position, bytes(data))

    def stream_ack(self, connection_id: str, stream: str, position: int) -> None:
        """Let the guest forget the output of a managed stream before *position*."""
        session, handle = self._live_stream(connection_id)
        if session.owner is not None:
            session.runtime.process_ack(handle, stream, position)

    @live_interaction
    async def stream_write(
        self, connection_id: str, data: bytes, sequence: int | None = None
    ) -> None:
        """Write bounded bytes to the stream stdin, a numbered piece only once.

        Raises:
            StreamEndedError: The stream takes no input any more.
            StreamPendingError: The input is not accepted yet.
        """
        if not data:
            raise ValueError("data must be non-empty bytes")
        if len(data) > STREAM_CHUNK_SIZE:
            raise ValueError("stream write exceeds the chunk limit")
        session, handle = await self._settled_stream(connection_id)
        if session.owner is None:
            await self._write_direct(session, handle, bytes(data), sequence)
            return
        writing = session.runtime.process_write(handle, bytes(data), sequence)
        try:
            await _within(writing, _INPUT_TIMEOUT, "The input is not accepted yet")
        except RuntimeError as exc:
            if isinstance(exc.__cause__, ProcessGoneError):
                raise StreamEndedError(str(exc)) from exc
            raise

    @staticmethod
    async def _write_direct(
        session: StreamSession,
        handle: ProcessHandle,
        data: bytes,
        sequence: int | None,
    ) -> None:
        """Write to a process nobody else keeps count for.

        A repeated number joins the first write of it. After a failed write the
        input has a hole, so the stream takes no more.
        """
        if sequence is None:
            async with session.write_lock:
                await session.runtime.process_write(handle, data)
            return
        if sequence <= session.applied:
            return
        if session.writing is None or session.writing[0] != sequence:
            if sequence != session.applied + 1:
                raise ValueError("stream input is out of order")

            async def write() -> None:
                async with session.write_lock:
                    await session.runtime.process_write(handle, data)
                session.applied = sequence

            session.writing = (sequence, asyncio.create_task(write()))
        try:
            await asyncio.shield(session.writing[1])
        except RuntimeError as exc:
            raise StreamEndedError(str(exc)) from exc

    @live_interaction
    async def stream_write_eof(self, connection_id: str) -> None:
        """Half-close the stream stdin (graceful EOF); repeats change nothing."""
        session, handle = await self._settled_stream(connection_id)
        async with session.write_lock:
            if not session.input_ended:
                await _within(
                    session.runtime.process_write_eof(handle),
                    _INPUT_TIMEOUT,
                    "The end of the input is not accepted yet",
                )
                session.input_ended = True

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

    async def record_end(self, session: StreamSession, end: StreamEnd) -> None:
        """Remember how a stream ended until the backend knows it.

        For a managed stream the runner's next process still knows it, unless
        the disk is full: the backend hears of the end in any case.
        """
        if session.owner is not None:
            try:
                await self._intents().record_end(
                    end.connection_id, end.exit_code, end.error
                )
            except sqlite3.Error:
                logger.exception(
                    "stream_end_not_recorded", connection_id=end.connection_id
                )
            return
        self._ended[end.connection_id] = replace(session, handle=None, closed=True)
        if len(self._ended) > _REMEMBERED_ENDS:
            self._ended.popitem(last=False)

    async def end_delivered(self, connection_id: str) -> None:
        """Note that the end of a stream need not be told any more."""
        if self.intent_store is not None:
            await self.intent_store.end_delivered(connection_id)
