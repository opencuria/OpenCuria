"""Claude SDK transport backed by a runner-managed workspace process.

This intentionally implements the SDK's pinned ``Transport`` protocol rather
than using its local subprocess transport: Claude Code runs inside the selected
workspace, not on the backend host.
"""

from __future__ import annotations

import asyncio
import codecs
import json
import posixpath
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import Any

import structlog
from claude_agent_sdk import ProcessError, Transport
from typing_extensions import override

from apps.harness.access.base import (
    StreamClosedError,
    WorkspaceAccessor,
    WorkspaceByteStream,
)
from apps.harness.access.guest import guest_of
from apps.harness.access.process_launch import ProcessStreamLaunch

log = structlog.get_logger(__name__)

MAX_JSON_LINE_BYTES = 8 * 1024 * 1024


def _check_line_size(text: str) -> None:
    """Refuse an NDJSON line (or unterminated rest) above the size limit."""
    if len(text.encode("utf-8")) > MAX_JSON_LINE_BYTES:
        raise ValueError("Claude SDK JSON message exceeds size limit")


class ClaudeWorkspaceTransport(Transport):
    """Adapt ``WorkspaceByteStream`` to Claude Agent SDK's raw NDJSON API."""

    #: Bound for starting the remote process.
    OPEN_TIMEOUT_S = 45.0
    #: Bound for the process exit and the final stream close.
    CLOSE_TIMEOUT_S = 12.0

    def __init__(
        self,
        accessor: WorkspaceAccessor,
        command: list[str],
        *,
        cwd: str,
        env: dict[str, str],
        owner: dict[str, str] | None = None,
    ) -> None:
        self._accessor = accessor
        self._command = list(command)
        self._cwd = cwd
        self._env = dict(env)
        self._owner = dict(owner) if owner else None
        #: Sees each message of the CLI before the SDK acts on it.
        self.on_message: Callable[[dict[str, Any]], None] | None = None
        self._stream: WorkspaceByteStream | None = None
        self._ready = False
        self._closed = False
        self._input_ended = False
        self._write_lock = asyncio.Lock()

    @override
    async def connect(self) -> None:
        """Open the remote Claude Code process once."""
        if self._stream is not None:
            return
        launch = ProcessStreamLaunch(
            self._command,
            self._cwd,
            self._env,
            timeout=self.OPEN_TIMEOUT_S,
            owner=self._owner,
        )
        try:
            self._stream = await asyncio.wait_for(
                self._accessor.open_process(launch),
                timeout=self.OPEN_TIMEOUT_S,
            )
        except TimeoutError as exc:
            raise TimeoutError("Claude process startup timed out") from exc
        self._ready = True

    @override
    async def write(self, data: str) -> None:
        """Write SDK control JSON as bounded UTF-8 chunks."""
        encoded = data.encode("utf-8")
        async with self._write_lock:
            stream = self._stream
            if stream is None or not self.is_ready() or self._input_ended:
                raise StreamClosedError("Claude workspace transport is not writable")
            for offset in range(0, len(encoded), WorkspaceByteStream.MAX_CHUNK_SIZE):
                await stream.send(
                    encoded[offset : offset + WorkspaceByteStream.MAX_CHUNK_SIZE]
                )

    @override
    def read_messages(self) -> AsyncIterator[dict[str, Any]]:
        """Read complete JSON objects from the remote NDJSON stream."""
        return self._read_messages()

    async def _read_messages(self) -> AsyncGenerator[dict[str, Any], None]:
        stream = self._stream
        if stream is None:
            raise StreamClosedError("Claude workspace transport is not connected")
        try:
            async for line in self._lines(stream):
                value = self._parse_line(line)
                if value is None:
                    continue
                if self.on_message is not None:
                    self.on_message(value)
                yield self._workspace_paths(value)
            exit_code = await asyncio.wait_for(
                stream.wait_closed(), timeout=self.CLOSE_TIMEOUT_S
            )
            if exit_code not in (None, 0):
                raise ProcessError(
                    "Claude Code process exited unsuccessfully", exit_code
                )
        except asyncio.CancelledError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            await self.close()
            raise ValueError("Claude SDK stream contained invalid NDJSON") from exc
        except Exception:
            await self.close()
            raise

    @staticmethod
    async def _lines(stream: WorkspaceByteStream) -> AsyncGenerator[str, None]:
        """Yield the size-bounded lines of the stream, then its unterminated rest."""
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        pending = ""
        while chunk := await stream.receive():
            pending += decoder.decode(bytes(chunk), final=False)
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                _check_line_size(line)
                yield line
            _check_line_size(pending)
        pending += decoder.decode(b"", final=True)
        if pending.strip():
            yield pending

    def _workspace_paths(self, message: dict[str, Any]) -> dict[str, Any]:
        r"""Give the SDK workspace paths where native guests report their own.

        The SDK keys mirrored transcripts by ``filePath`` relative to the POSIX
        ``CLAUDE_CONFIG_DIR/projects``; a native Windows CLI reports
        ``C:\\workspace\\...`` there. Paths outside the workspace stay as
        reported, so the SDK drops those frames.
        """
        path = message.get("filePath")
        if message.get("type") != "transcript_mirror" or not isinstance(path, str):
            return message
        mapped = guest_of(self._accessor).to_workspace_path(path)
        if mapped is None or mapped == path:
            return message
        return {**message, "filePath": posixpath.normpath(mapped)}

    @staticmethod
    def _parse_line(line: str) -> dict[str, Any] | None:
        """Parse one JSON record, ignoring blank lines, diagnostics and keep-alives."""
        stripped = line.strip()
        if not stripped:
            return None
        if not stripped.startswith("{"):
            try:
                value = json.loads(stripped)
            except json.JSONDecodeError:
                # The SDK CLI occasionally writes [SandboxDebug] diagnostics
                # to stdout. They are not NDJSON protocol messages.
                return None
        else:
            value = json.loads(stripped)
        if not isinstance(value, dict):
            raise TypeError("Claude SDK stream record must be a JSON object")
        if value.get("type") == "keep_alive":
            # Liveness lines for the host, not SDK messages. Passed on, one
            # after an error result would make the SDK report the CLI's
            # deliberate nonzero exit as a crash instead of that result.
            return None
        return value

    @override
    def is_ready(self) -> bool:
        """Return whether the underlying workspace stream is open."""
        return self._ready and not self._closed

    @override
    async def end_input(self) -> None:
        """Half-close stdin once, allowing the CLI to flush its transcript."""
        async with self._write_lock:
            if self._stream is None or self._input_ended:
                return
            self._input_ended = True
            await self._stream.send_eof()

    @override
    async def close(self) -> None:
        """Close the remote stream, bounding waits and remaining idempotent."""
        if self._closed:
            return
        self._closed = True
        self._ready = False
        stream, self._stream = self._stream, None
        if stream is None:
            return
        # The runner owns last-resort process cleanup for a broken workspace
        # stream; never let remote teardown fail or hang the harness.
        try:
            if not self._input_ended:
                self._input_ended = True
                await self._attempt(asyncio.wait_for(stream.send_eof(), timeout=2.0))
            await self._attempt(asyncio.wait_for(stream.wait_closed(), timeout=5.0))
        finally:
            await self._attempt(
                asyncio.wait_for(stream.aclose(), timeout=self.CLOSE_TIMEOUT_S)
            )

    @staticmethod
    async def _attempt(operation: Awaitable[object]) -> None:
        """Await one bounded teardown step; a failure is only logged."""
        try:
            await operation
        except Exception:
            log.debug(
                "claude_transport_teardown_step_failed", exc_info=True, secret_safe=True
            )


__all__ = ["MAX_JSON_LINE_BYTES", "ClaudeWorkspaceTransport"]
