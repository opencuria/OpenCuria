"""Commands and unmanaged processes inside guests as SSH sessions."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import shlex
import uuid
from collections.abc import AsyncGenerator, AsyncIterable
from typing import TypeGuard

import asyncssh
import structlog
from typing_extensions import override

from src.runtime.base import (
    CommandOutputLimitError,
    GuestCommand,
    ProcessHandle,
)
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import ProcessLaunch
from src.runtime.stream_wrapper import (
    shell_quote_argv,
    stream_wrapper_argv,
    validated_env,
)

from .guest_os import WINDOWS
from .ssh import LoginShellError, OutputMark, QemuSSH, open_channel

logger = structlog.get_logger(__name__)


#: Bytes read per call from a bounded command's stdout or stderr.
_EXEC_READ_CHUNK = 64 * 1024
#: Bytes of an in-memory archive handed to the SSH channel at a time.
_UPLOAD_BLOCK = 1024 * 1024
#: Longest wait (seconds) for a stream process to take its input, below the 15 s
#: the backend waits for the acknowledgement of a write.
_STDIN_DRAIN_TIMEOUT = 5


#: SSH processes opened in binary mode (``encoding=None``), as behind every
#: handle this runtime returns. AsyncSSH cannot infer the stream type from
#: ``encoding``, so each opened process declares it.
GuestProcess = asyncssh.SSHClientProcess[bytes]


def _is_guest_process(value: object) -> TypeGuard[GuestProcess]:
    """Whether *value* is an SSH process (this runtime opens them in binary mode)."""
    return isinstance(value, asyncssh.SSHClientProcess)


def _guest_process(handle: ProcessHandle) -> GuestProcess:
    """Return the SSH process behind a handle this runtime created."""
    process = handle.handle
    if not _is_guest_process(process):
        raise TypeError("The handle was not opened by the QEMU runtime")
    return process


async def _read_bounded(
    process: GuestProcess, mark: OutputMark, max_output: int
) -> tuple[bytes, bytes]:
    """Drain stdout and stderr; raise once together they exceed *max_output*."""
    remaining = max_output

    async def drain(stream: asyncssh.SSHReader[bytes]) -> bytes:
        nonlocal remaining
        await mark.skip_to(stream)
        data = bytearray()
        while chunk := await stream.read(_EXEC_READ_CHUNK):
            remaining -= len(chunk)
            if remaining < 0:
                raise CommandOutputLimitError(max_output)
            data += chunk
        return bytes(data)

    readers = [
        asyncio.ensure_future(drain(process.stdout)),
        asyncio.ensure_future(drain(process.stderr)),
    ]
    try:
        stdout, stderr = await asyncio.gather(*readers)
    finally:
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
    return stdout, stderr


async def _archive_blocks(
    data: bytes | AsyncIterable[bytes],
) -> AsyncGenerator[bytes, None]:
    """Yield an archive in blocks, so the SSH send buffer never holds it whole."""
    if isinstance(data, bytes):
        for start in range(0, len(data), _UPLOAD_BLOCK):
            yield data[start : start + _UPLOAD_BLOCK]
        return
    async for block in data:
        yield block


#: Longest transport command for Windows guests: Win32-OpenSSH truncates exec
#: commands near 8 KiB (measured), far below the CreateProcess limit.
_WINDOWS_COMMAND_LIMIT = 7500
#: Reads as much as it gets: Win32-OpenSSH now and then loses the end of an input
#: when several sessions start at once.
_UPLOAD_SCRIPT = (
    'export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"\n'
    "umask 077 && head -c {size} > {path} && chmod 700 {path}\n"
)


class QemuGuestExec(QemuSSH):
    """Run bounded commands and process streams in guests."""

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        """Run a command over SSH with stdin closed.

        Output beyond ``max_output`` bytes and cancellation of the caller close
        the SSH channel, which ends the guest command with SIGPIPE/SIGHUP.
        """
        ssh = await self._get_ssh(instance_id)
        shell = self._build_shell_command(command.argv, command.workdir, command.env)
        mark = OutputMark()
        cmd_str = await self._guest_command(instance_id, mark.before(shell))
        process: GuestProcess = await open_channel(
            ssh.create_process(cmd_str, encoding=None)
        )
        try:
            process.stdin.write_eof()
            stdout, stderr = await _read_bounded(process, mark, command.max_output)
            await process.wait_closed()
        finally:
            process.close()
        exit_code = self._require_exit_status(process)
        return exit_code, (stdout + stderr).decode("utf-8", "replace")

    async def exec_with_input(
        self,
        instance_id: str,
        command: list[str],
        data: bytes,
        workdir: str | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str, str]:
        """Run a command with ``data`` on stdin; return exit code, stdout, stderr.

        For secrets that must not appear in a command line or a guest file.
        Output is bounded like :meth:`exec_command_wait`. As for a script, the end
        of the input is where it was announced.
        """
        ssh = await self._get_ssh(instance_id)
        mark = OutputMark()
        shell = self._build_shell_command(command, workdir)
        guest_command = await self._guest_command(
            instance_id, mark.before(f"head -c {len(data)} | {{ {shell}; }}")
        )
        process: GuestProcess = await open_channel(
            ssh.create_process(guest_command, encoding=None)
        )
        try:
            process.stdin.write(data)
            process.stdin.write_eof()
            stdout, stderr = await _read_bounded(process, mark, max_output)
            await process.wait_closed()
        finally:
            process.close()
        code = self._require_exit_status(process)
        return (
            code,
            bytes(stdout).decode("utf-8", "replace"),
            bytes(stderr).decode("utf-8", "replace"),
        )

    async def _guest_command(self, instance_id: str, cmd_str: str) -> str:
        """Return the transport form of a shell command for this guest.

        Linux guests receive the command unchanged. Win32-OpenSSH passes a
        command through a Windows command line that mangles quotes and
        backslashes in larger scripts, so Windows guests receive a base64
        payload run through process substitution (stdin stays the command's
        own) with the GNU tools ahead of System32's find, sort and tar. The full
        path keeps clear of the bash that WSL puts there.
        Commands beyond the command-line limit are uploaded as a script first.
        """
        if (await self._resolve_guest(instance_id)).name != WINDOWS:
            return cmd_str
        script = f'export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"\n{cmd_str}\n'
        encoded = base64.b64encode(script.encode()).decode("ascii")
        wrapped = f"/bin/bash <(printf %s {encoded}|base64 -d)"
        if len(wrapped) <= _WINDOWS_COMMAND_LIMIT:
            return wrapped
        return await self._guest_script(instance_id, script)

    async def _guest_script(self, instance_id: str, script: str) -> str:
        """Upload a self-deleting script over stdin; return its single-token path."""
        path = guest_temp_path(f"opencuria-cmd-{uuid.uuid4().hex}.sh")
        content = f'#!/bin/bash\nrm -f "$0"\n{script}'.encode()
        ssh = await self._get_ssh(instance_id)
        upload_script = _UPLOAD_SCRIPT.format(path=path, size=len(content))
        uploader = base64.b64encode(upload_script.encode()).decode()
        upload: GuestProcess = await open_channel(
            ssh.create_process(
                f"/bin/bash <(printf %s {uploader}|base64 -d)", encoding=None
            )
        )
        try:
            upload.stdin.write(content)
            upload.stdin.write_eof()
            await upload.wait_closed()
        finally:
            upload.close()
        if self._require_exit_status(upload) != 0:
            raise RuntimeError("Guest command could not be uploaded")
        return path

    @staticmethod
    def _require_exit_status(
        process: GuestProcess
        | asyncssh.SSHClientProcess[str]
        | asyncssh.SSHCompletedProcess,
    ) -> int:
        """Require exit evidence where the execution contract promises an int."""
        try:
            code = process.exit_status
        except (OSError, asyncssh.Error):
            code = None
        if code is None:
            raise RuntimeError("QEMU command exit status is unknown")
        return int(code)

    def _build_shell_command(
        self,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
    ) -> str:
        """Build a shell command string with optional workdir and env.

        Workdir, env values and argv words are shell-quoted, so model or
        user supplied values stay data; env keys must be identifiers and
        an invalid one raises ``ValueError`` before anything runs.
        """
        parts: list[str] = ['export PATH="$HOME/.local/bin:$PATH"']
        parts.extend(
            f"export {key}={shlex.quote(value)}"
            for key, value in validated_env(env).items()
        )
        if workdir:
            parts.append(f"cd -- {shlex.quote(workdir)}")
        parts.append(shell_quote_argv([str(word) for word in command]))
        return " && ".join(parts)

    def is_transport_failure(self, error: BaseException) -> bool:
        """Refused SSH channels and lost connections are transport failures."""
        seen: set[int] = set()
        current: BaseException | None = error
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            if isinstance(
                current,
                (asyncssh.ChannelOpenError, asyncssh.DisconnectError, ConnectionError),
            ):
                return True
            current = current.__cause__ or current.__context__
        return False

    def _stream_pidfile(self) -> str:
        """Return a fresh pidfile path for one stream process."""
        return guest_temp_path(f"opencuria-stream-{uuid.uuid4().hex}.pid")

    def _build_stream_kill_command(self, pidfile: str) -> str:
        """Build a static kill command for one stream pidfile (no interpolation).

        Reads the session pid from the runner-generated *pidfile* and
        delivers TERM to the process group, waits briefly, then KILLs
        the group.  The only variable part is the pidfile path, safely
        single-quoted.
        """
        quoted = "'" + pidfile.replace("'", "'\\''") + "'"
        return (
            f"pidfile={quoted}; "
            'pid=""; '
            'if [ -f "$pidfile" ]; then '
            'pid=$(cat "$pidfile" 2>/dev/null); fi; '
            "case \"$pid\" in ''|*[!0-9]*) exit 0;; esac; "
            'kill -TERM -"$pid" 2>/dev/null || '
            'kill -TERM "$pid" 2>/dev/null || true; '
            "for _ in 1 2 3 4 5 6 7 8 9 10; do "
            'kill -0 "$pid" 2>/dev/null || break; '
            "sleep 0.2; "
            "done; "
            'kill -KILL -"$pid" 2>/dev/null || '
            'kill -KILL "$pid" 2>/dev/null || true; '
            'rm -f "$pidfile"'
        )

    async def _kill_stream_tree(self, instance_id: str, pidfile: str) -> None:
        """Best-effort TERM/KILL of one stream process tree (separate SSH call)."""
        try:
            ssh = await self._get_ssh(instance_id)
            kill_cmd = self._build_stream_kill_command(pidfile)
            guest_command = await self._guest_command(instance_id, kill_cmd)
            proc: asyncssh.SSHClientProcess[str] = await open_channel(
                ssh.create_process(guest_command)
            )
            try:
                await proc.wait_closed()
            finally:
                proc.close()
        except Exception:
            # Best effort: the caller closes the channel either way.
            logger.warning("qemu_stream_kill_failed", exc_info=True)

    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        """Spawn a process that lives and ends with its SSH session."""
        if not launch.command:
            raise ValueError("command must be a non-empty argv list of str")
        if any("\x00" in part for part in launch.command):
            raise ValueError("command must not contain NUL bytes")
        if launch.process_profile is not None:
            raise ValueError("Isolated agent streams require managed identity")
        ssh = await self._get_ssh(instance_id)
        pidfile = self._stream_pidfile()
        argv = stream_wrapper_argv(
            pidfile, launch.workdir, launch.env, list(launch.command)
        )
        # Same quoting discipline as _build_shell_command: every argv
        # word is single-quoted so user values stay opaque to the shell.
        mark = OutputMark()
        cmd_str = await self._guest_command(
            instance_id, mark.before(f"exec {shell_quote_argv(argv)}")
        )
        process: GuestProcess = await open_channel(
            ssh.create_process(
                cmd_str,
                stdin=asyncssh.PIPE,
                stdout=asyncssh.PIPE,
                stderr=asyncssh.PIPE,
                encoding=None,  # binary mode: bytes on all three streams
            )
        )
        logger.info(
            "qemu_stream_spawned",
            instance_id=instance_id,
            pidfile=pidfile,
            # argv[0] only: full args may embed flags/paths that echo
            # secret-adjacent material; the wrapper pidfile correlates
            # with _kill_stream_tree diagnostics on failure.
            command=launch.command[0],
            workdir=launch.workdir or "",
        )
        return ProcessHandle(
            instance_id=instance_id,
            handle=process,
            metadata={
                "pidfile": pidfile,
                "pending_stdout": b"",
                "pending_stderr": b"",
                "mark_stdout": mark,
                "mark_stderr": mark,
            },
        )

    async def _stream_read_split(
        self, handle: ProcessHandle, stream: str, size: int
    ) -> bytes:
        if stream not in ("stdout", "stderr"):
            raise ValueError(f"unknown stream: {stream!r}")
        size = max(1, min(int(size), self.STREAM_CHUNK_SIZE))
        pending_key = f"pending_{stream}"
        pending = handle.metadata.get(pending_key)
        if isinstance(pending, bytes) and pending:
            out = pending[:size]
            handle.metadata[pending_key] = pending[size:]
            return out
        process = _guest_process(handle)
        reader = process.stdout if stream == "stdout" else process.stderr
        mark = handle.metadata.get(f"mark_{stream}")
        try:
            if reader.at_eof():
                return b""
            if isinstance(mark, OutputMark):
                await mark.skip_to(reader)
                del handle.metadata[f"mark_{stream}"]
            chunk = await reader.read(size)
        except (asyncssh.Error, OSError, LoginShellError):
            return b""
        if not chunk:
            return b""
        data = bytes(chunk)
        handle.metadata[pending_key] = data[size:]
        return data[:size]

    async def process_read(
        self,
        handle: ProcessHandle,
        stream: str = "stdout",
        size: int = 65536,
    ) -> bytes:
        """Read raw bytes from one split stream (``b""`` on EOF)."""
        if handle.closed:
            return b""
        return await self._stream_read_split(handle, stream, size)

    async def process_write(
        self, handle: ProcessHandle, data: bytes, sequence: int | None = None
    ) -> None:
        """Write raw bytes to the process stdin; nothing here counts them.

        The write waits while the guest reads slower than the sender writes, so
        input does not pile up here. The wait is bounded: a process that pauses
        reading slows its sender down but keeps its stream.
        """
        del sequence
        if handle.closed or not data:
            return
        process = _guest_process(handle)
        try:
            process.stdin.write(bytes(data))
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(process.stdin.drain(), _STDIN_DRAIN_TIMEOUT)
        except (asyncssh.Error, OSError, ValueError) as exc:
            raise RuntimeError(f"stream write failed: {exc}") from exc

    async def process_write_eof(
        self, handle: ProcessHandle, sequence: int | None = None
    ) -> None:
        """Half-close the process stdin (graceful EOF)."""
        del sequence
        if handle.closed:
            return
        process = _guest_process(handle)
        with contextlib.suppress(asyncssh.Error, OSError):
            process.stdin.write_eof()

    async def process_wait(self, handle: ProcessHandle) -> int | None:
        """Wait for the remote process tree to exit; return exit code.

        Returns ``None`` when the handle was already closed or the exit
        status is unknown — never a bogus exit 0 for a closed handle.
        """
        if handle.closed:
            return None
        process = _guest_process(handle)
        with contextlib.suppress(asyncssh.Error, OSError):
            await process.wait_closed()
        try:
            code = process.exit_status
        except (asyncssh.Error, OSError):
            code = None
        return int(code) if code is not None else None

    async def process_detach(self, handle: ProcessHandle) -> None:
        """Close only the existing SSH channel, never exec a replacement guest."""
        process = _guest_process(handle)
        process.close()
        with contextlib.suppress(asyncio.TimeoutError, asyncssh.Error, OSError):
            await asyncio.wait_for(process.wait_closed(), 5)
        handle.closed = True

    async def process_close(self, handle: ProcessHandle) -> bool | None:
        """Graceful stdin EOF, TERM/KILL the tree, close handles.

        Robust close order for the single-SSH-channel transport: the
        process-group kill runs on a *separate* SSH channel
        (``_kill_stream_tree`` uses the shared transport) so it never deadlocks
        against the closing session channel.  ``wait_closed``
        is only awaited once *before* the kill with a short timeout and
        never again after ``close()`` (which already implies closure), so
        a channel the kill already tore down cannot hang the close.
        """
        if handle.closed:
            return None
        handle.closed = True
        process = _guest_process(handle)
        pidfile = str(handle.metadata.get("pidfile", ""))
        exit_status: int | None = None
        try:
            exit_status = process.exit_status
        except (asyncssh.Error, OSError):
            exit_status = None
        # stdin EOF first while the handle is still usable.
        with contextlib.suppress(Exception):
            await self.process_write_eof(handle)
        # NOTE: process_write_eof early-returns on handle.closed, so the
        # raw write_eof is attempted directly here as well.
        with contextlib.suppress(asyncssh.Error, OSError):
            process.stdin.write_eof()
        try:
            await asyncio.wait_for(process.wait_closed(), timeout=5)
            exited_early = True
        except (asyncio.TimeoutError, asyncssh.Error, OSError):
            exited_early = False
        if pidfile:
            await self._kill_stream_tree(handle.instance_id, pidfile)
        with contextlib.suppress(asyncssh.Error, OSError):
            process.close()
        if not exited_early:
            # Single bounded grace wait after close(); never a second
            # unbounded wait — close() already tore the channel down.
            with contextlib.suppress(asyncio.TimeoutError, asyncssh.Error, OSError):
                await asyncio.wait_for(process.wait_closed(), timeout=5)
        try:
            final_status = process.exit_status
        except (asyncssh.Error, OSError):
            final_status = None
        logger.info(
            "qemu_stream_closed",
            pidfile=pidfile,
            exited_early=exited_early,
            exit_status_at_close=exit_status,
            exit_status_final=final_status,
        )
        return None

    async def put_archive(
        self, instance_id: str, path: str, data: bytes | AsyncIterable[bytes]
    ) -> None:
        """Upload a tar archive to the VM and extract it at the given path."""
        ssh = await self._get_ssh(instance_id)
        quoted_path = shlex.quote(path)
        # Ensure target directory exists
        await self._run_guest(
            ssh,
            await self._guest_command(instance_id, f"mkdir -p {quoted_path}"),
            check=True,
        )
        # Upload and extract via stdin pipe
        # encoding=None is required to write raw bytes (binary mode)
        extract = await self._guest_command(instance_id, f"tar xf - -C {quoted_path}")
        process: GuestProcess = await open_channel(
            ssh.create_process(extract, stdin=asyncssh.PIPE, encoding=None)
        )
        try:
            # A tar that ended early closes the pipe; as for one that failed on
            # the last bytes, callers check what they uploaded.
            with contextlib.suppress(BrokenPipeError):
                async for block in _archive_blocks(data):
                    process.stdin.write(block)
                    await process.stdin.drain()
                process.stdin.write_eof()
            await process.wait()
        finally:
            process.close()
