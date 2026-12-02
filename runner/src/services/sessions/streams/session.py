"""Stream sessions: limits, parameter validation and byte transfer."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import structlog

from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle, RuntimeBackend
from src.runtime.fencing import live_interaction
from src.services.capture_fence import CaptureFence

from .intents import StreamIntentStore

logger = structlog.get_logger(__name__)


#: Max generic stream sessions per workspace (process + TCP relay). Agents'
#: MCP servers and engines share it with the app gateway's connections
#: (the backend keeps those to at most 10 per workspace).
STREAM_MAX_PER_WORKSPACE = 16
#: Most raw bytes per stream read or write (one ACKed backend round trip).
STREAM_CHUNK_SIZE = 1024 * 1024
#: Seconds a close waits for an in-flight spawn to settle.
STREAM_SETTLE_TIMEOUT = 5.0
#: Persistent guest root; close tombstones must survive runner/guest restart.
STREAM_CONTROL_ROOT = "/var/lib/opencuria/streams"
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


@dataclass
class StreamSession:
    """One generic bidirectional stream bound to a workspace."""

    connection_id: str
    workspace_id: uuid.UUID
    kind: str  # "process" | "tcp"
    handle: ProcessHandle | None
    runtime: RuntimeBackend
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    closed: bool = False
    owner: dict[str, str] | None = None
    spawn_settled: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Task | None = None


class StreamSessions:
    """Track stream sessions and move their bytes."""

    def __init__(
        self,
        runtime: RuntimeBackend | None = None,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo] | None = None,
        get_runtime: Callable[[uuid.UUID], RuntimeBackend] | None = None,
        sanitize_exec_workdir: Callable[[str], str] | None = None,
        *,
        state_dir: str | Path | None = None,
        lease_store: object | None = None,
        epoch: str | None = None,
    ) -> None:
        self.epoch = epoch
        self.lease_store = lease_store
        self.intent_store = StreamIntentStore(state_dir) if state_dir else None
        self.capture_fence: CaptureFence | None = None
        self._runtime = runtime
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        self._sanitize_exec_workdir = sanitize_exec_workdir
        self._streams: dict[str, StreamSession] = {}
        self._streams_guard = asyncio.Lock()

    @staticmethod
    def _sanitize_stream_connection_id(connection_id: str) -> str:
        """Validate a stream connection id (opaque, bounded, fail-closed)."""
        cleaned = (connection_id or "").strip()
        if (
            not cleaned
            or len(cleaned) > 128
            or "\x00" in cleaned
            or "\n" in cleaned
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", cleaned)
        ):
            raise ValueError(f"Invalid connection_id: {connection_id!r}")
        return cleaned

    @staticmethod
    def _sanitize_stream_env(
        env: dict[str, str] | None,
    ) -> dict[str, str]:
        """Validate explicit stream env (least privilege: no credential sourcing).

        Only explicitly passed entries reach the child; persistent
        workspace credential files are never sourced for streams.
        """
        if not env:
            return {}
        if not isinstance(env, dict) or len(env) > 64:
            raise ValueError("Invalid stream env")
        cleaned: dict[str, str] = {}
        for key, value in env.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise ValueError("Invalid stream env entry")
            if len(key) > 128 or len(value) > 8192:
                raise ValueError("Invalid stream env entry")
            if "\x00" in key or "\x00" in value or "\n" in key:
                raise ValueError("Invalid stream env entry")
            upper = key.upper()
            if upper in STREAM_BLOCKED_ENV_EXACT or any(
                upper.startswith(prefix) for prefix in STREAM_BLOCKED_ENV_PREFIXES
            ):
                raise ValueError(f"env var '{key}' is blocked for streams")
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ValueError(f"Invalid env var name: {key!r}")
            cleaned[key] = value
        return cleaned

    @staticmethod
    def _sanitize_stream_command(command: object) -> list[str]:
        """Validate a stream argv list (never shell-joined)."""
        if not isinstance(command, list) or not command:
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

    def _stream_count_for_workspace(self, workspace_id: uuid.UUID) -> int:
        """Return the number of live streams bound to *workspace_id*."""
        return sum(
            1
            for session in self._streams.values()
            if session.workspace_id == workspace_id and not session.closed
        )

    def get_stream(self, connection_id: str) -> StreamSession:
        """Return the live session for *connection_id* or raise.

        Sessions still reserving their spawn (``handle is None``) are
        not yet usable and report as unknown — callers retry after the
        start ACK instead of observing a half-open handle.

        Public (workspace-scoped callers such as the websocket layer use
        this instead of reaching into ``_streams``).
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        session = self._streams.get(conn_id)
        if session is None or session.closed or session.handle is None:
            raise ValueError(f"Unknown stream: {conn_id!r}")
        return session

    @live_interaction
    async def stream_read_once(
        self,
        connection_id: str,
        stream: str = "stdout",
        size: int = STREAM_CHUNK_SIZE,
    ) -> bytes:
        """Read one bounded chunk from one stream (``b""`` on EOF)."""
        session = self.get_stream(connection_id)
        if stream not in ("stdout", "stderr"):
            raise ValueError(f"unknown stream: {stream!r}")
        data = await session.runtime.process_read(
            session.handle, stream, max(1, min(int(size), STREAM_CHUNK_SIZE))
        )
        return bytes(data)

    @live_interaction
    async def stream_write(self, connection_id: str, data: bytes) -> None:
        """Write bounded bytes to the stream stdin (per-connection locked)."""
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise ValueError("data must be non-empty bytes")
        if len(data) > STREAM_CHUNK_SIZE:
            raise ValueError("stream write exceeds the chunk limit")
        session = self.get_stream(connection_id)
        async with session.write_lock:
            await session.runtime.process_write(session.handle, bytes(data))

    @live_interaction
    async def stream_write_eof(self, connection_id: str) -> None:
        """Half-close the stream stdin (graceful EOF)."""
        session = self.get_stream(connection_id)
        async with session.write_lock:
            await session.runtime.process_write_eof(session.handle)

    async def stream_wait(self, connection_id: str) -> int | None:
        """Wait for the stream process tree to exit; return exit code.

        Returns ``None`` when the SSH channel has no exit status. The websocket
        pump then omits ``exit_code``.
        """
        session = self.get_stream(connection_id)
        code = await session.runtime.process_wait(session.handle)
        logger.info(
            "stream_wait_result",
            connection_id=connection_id,
            exit_code=code,
        )
        return code

    async def stream_record(self, connection_id: str) -> dict | None:
        """Return a persisted association including closing/closed tombstones."""
        if self.intent_store:
            return await self.intent_store.get(
                self._sanitize_stream_connection_id(connection_id)
            )
        return None
