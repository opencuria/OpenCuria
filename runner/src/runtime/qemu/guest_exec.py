"""Commands, PTYs and managed processes inside guests over SSH."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import shlex
import uuid

import asyncssh
import structlog
from asyncssh.constants import PTY_IUTF8

from src.runtime.agent_env import ProcessProfile, isolated_agent_env_preamble
from src.runtime.base import CommandOutputLimitError, ProcessHandle, PtyHandle
from src.runtime.managed_process import managed_argv, managed_isolated_argv
from src.runtime.stream_wrapper import (
    shell_quote_argv,
    stream_wrapper_argv,
    validated_env,
)

from .guest_os import LINUX, WINDOWS
from .ssh import QemuSSH

logger = structlog.get_logger(__name__)


# Terminal clients send UTF-8. Without IUTF8 the guest line discipline erases
# one byte per Backspace and leaves invisible fragments in line-buffered input.
_TERMINAL_MODES = {PTY_IUTF8: 1}

#: Bytes read per call from a bounded command's stdout or stderr.
_EXEC_READ_CHUNK = 64 * 1024


async def _read_bounded(
    process: asyncssh.SSHClientProcess, max_output: int
) -> tuple[bytes, bytes]:
    """Drain stdout and stderr; raise once together they exceed *max_output*."""
    remaining = max_output

    async def drain(stream: asyncssh.SSHReader) -> bytes:
        nonlocal remaining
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


#: Longest transport command for Windows guests: Win32-OpenSSH truncates exec
#: commands near 8 KiB (measured), far below the CreateProcess limit.
_WINDOWS_COMMAND_LIMIT = 7500
_UPLOAD_SCRIPT = (
    'export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"\n'
    "umask 077 && cat > {path} && chmod 700 {path}\n"
)


class QemuGuestExec(QemuSSH):
    """Run bounded commands, terminals and process streams in guests."""

    async def exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        """Execute a command and wait for completion; stdin is closed.

        Output beyond *max_output* bytes and cancellation of the caller close
        the SSH channel, which ends the guest command with SIGPIPE/SIGHUP.
        """
        ssh = await self._get_ssh(instance_id)
        cmd_str = await self._guest_command(
            instance_id, self._build_shell_command(command, workdir, env)
        )
        process = await ssh.create_process(cmd_str, encoding=None)
        try:
            process.stdin.write_eof()
            stdout, stderr = await _read_bounded(process, max_output)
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
        Output is bounded like :meth:`exec_command_wait`.
        """
        ssh = await self._get_ssh(instance_id)
        process = await ssh.create_process(
            await self._guest_command(
                instance_id, self._build_shell_command(command, workdir)
            ),
            encoding=None,
        )
        try:
            process.stdin.write(data)
            process.stdin.write_eof()
            stdout, stderr = await _read_bounded(process, max_output)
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
        own) with the GNU tools ahead of System32's find, sort and tar.
        Commands beyond the command-line limit are uploaded as a script first.
        """
        if (await self._resolve_guest(instance_id)).name != WINDOWS:
            return cmd_str
        script = f'export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"\n{cmd_str}\n'
        encoded = base64.b64encode(script.encode()).decode("ascii")
        wrapped = f"bash <(printf %s {encoded}|base64 -d)"
        if len(wrapped) <= _WINDOWS_COMMAND_LIMIT:
            return wrapped
        return await self._guest_script(instance_id, script)

    async def _guest_script(self, instance_id: str, script: str) -> str:
        """Upload a self-deleting script over stdin; return its single-token path."""
        path = f"/tmp/opencuria-cmd-{uuid.uuid4().hex}.sh"
        ssh = await self._get_ssh(instance_id)
        uploader = base64.b64encode(_UPLOAD_SCRIPT.format(path=path).encode()).decode()
        upload = await ssh.create_process(
            f"bash <(printf %s {uploader}|base64 -d)", encoding=None
        )
        try:
            upload.stdin.write(f'#!/bin/bash\nrm -f "$0"\n{script}'.encode())
            upload.stdin.write_eof()
            await upload.wait_closed()
        finally:
            upload.close()
        if self._require_exit_status(upload) != 0:
            raise RuntimeError("Guest command could not be uploaded")
        return path

    @staticmethod
    def _require_exit_status(
        process: asyncssh.SSHClientProcess | asyncssh.SSHCompletedProcess,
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

    async def exec_pty(
        self,
        instance_id: str,
        cols: int = 80,
        rows: int = 24,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        command: list[str] | None = None,
    ) -> PtyHandle:
        """Open an interactive PTY session via SSH."""
        ssh = await self._get_ssh(instance_id)
        cmd_str = self._build_shell_command(
            command or ["/bin/bash", "-l"],
            workdir=workdir or "/workspace",
            env=env,
        )
        if (await self._resolve_guest(instance_id)).name != LINUX:
            # Win32-OpenSSH appends a PTY command to the shell's command line
            # without quoting; a single-token launcher keeps it intact.
            cmd_str = await self._guest_script(
                instance_id,
                f'export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"\n{cmd_str}\n',
            )
        process = await ssh.create_process(
            cmd_str,
            term_type="xterm-256color",
            term_size=(cols, rows),
            term_modes=_TERMINAL_MODES,
            encoding=None,  # binary mode
        )

        return PtyHandle(
            instance_id=instance_id,
            handle=process,
            metadata={"cols": cols, "rows": rows},
        )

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

    async def pty_read(self, handle: PtyHandle, size: int = 4096) -> bytes:
        """Read raw bytes from the PTY. Returns b'' on EOF."""
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        try:
            if process.stdout.at_eof():
                return b""
            chunk = await process.stdout.read(size)
            return chunk if chunk else b""
        except (asyncssh.Error, OSError):
            return b""

    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        """Send data to the PTY's stdin."""
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        process.stdin.write(data)

    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        """Resize the PTY terminal."""
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        process.change_terminal_size(cols, rows)
        handle.metadata["cols"] = cols
        handle.metadata["rows"] = rows

    async def pty_close(self, handle: PtyHandle) -> None:
        """Close the PTY SSH session and release its guest session slot."""
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        handle.closed = True
        # A half-closed channel rejects EOF; it must still be closed.
        with contextlib.suppress(Exception):
            process.stdin.write_eof()
        try:
            process.close()
            await process.wait_closed()
        except Exception:
            pass

    def _stream_pidfile(self) -> str:
        """Return a fresh pidfile path for one stream process."""
        return f"/tmp/opencuria-stream-{uuid.uuid4().hex}.pid"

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
            proc = await ssh.create_process(
                await self._guest_command(instance_id, kill_cmd)
            )
            await proc.wait_closed()
        except Exception:
            logger.warning("qemu_stream_kill_failed")

    @property
    def supports_managed_process(self) -> bool:
        """Support durable guest stream supervision and fenced recovery."""
        return True

    async def spawn_process(
        self,
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        control_path: str | None = None,
        expected_token: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
        isolated_home: str | None = None,
    ) -> ProcessHandle:
        """Spawn a non-TTY bidirectional process (stdin/stdout/stderr split)."""
        if not command or not all(isinstance(part, str) for part in command):
            raise ValueError("command must be a non-empty argv list of str")
        if any("\x00" in part for part in command):
            raise ValueError("command must not contain NUL bytes")
        ssh = await self._get_ssh(instance_id)
        if control_path and expected_token is None:
            expected_token = await self.probe_managed_token(instance_id)
        pidfile = self._stream_pidfile()
        if process_profile is not None:
            if not control_path or expected_token is None or isolated_home is None:
                raise ValueError("Isolated agent streams require managed identity")
            argv = managed_isolated_argv(
                control_path,
                workdir,
                list(command),
                expected_token=expected_token,
                isolated_home=isolated_home,
                env=env,
                process_profile=process_profile,
            )
        elif control_path:
            argv = managed_argv(
                control_path,
                workdir,
                env,
                list(command),
                expected_token=expected_token,
            )
        else:
            argv = stream_wrapper_argv(pidfile, workdir, env, list(command))
        # Same quoting discipline as _build_shell_command: every argv
        # word is single-quoted so user values stay opaque to the shell.
        cmd_str = await self._guest_command(instance_id, shell_quote_argv(argv))
        process = await ssh.create_process(
            cmd_str,
            stdin=asyncssh.PIPE,
            stdout=asyncssh.PIPE,
            stderr=asyncssh.PIPE,
            encoding=None,  # binary mode: bytes on all three streams
        )
        if process_profile is not None:
            try:
                process.stdin.write(
                    isolated_agent_env_preamble(env, process_profile=process_profile)
                )
                await process.stdin.drain()
            except Exception:
                process.close()
                raise
        handle = ProcessHandle(instance_id=instance_id, handle=process)
        handle.metadata.update(
            {
                "pidfile": pidfile,
                "control_path": control_path,
                "expected_token": expected_token,
                "pending_stdout": b"",
                "pending_stderr": b"",
            }
        )
        logger.info(
            "qemu_stream_spawned",
            instance_id=instance_id,
            pidfile=pidfile,
            # argv[0] only: full args may embed flags/paths that echo
            # secret-adjacent material; the wrapper pidfile correlates
            # with _kill_stream_tree diagnostics on failure.
            command=next(iter(command), ""),
            workdir=workdir or "",
        )
        return handle

    async def _stream_read_split(
        self, handle: ProcessHandle, stream: str, size: int
    ) -> bytes:
        if stream not in ("stdout", "stderr"):
            raise ValueError(f"unknown stream: {stream!r}")
        size = max(1, min(int(size), self.STREAM_CHUNK_SIZE))
        pending_key = f"pending_{stream}"
        pending: bytes = handle.metadata.get(pending_key, b"")
        if pending:
            out = pending[:size]
            handle.metadata[pending_key] = pending[size:]
            return out
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        reader = process.stdout if stream == "stdout" else process.stderr
        try:
            if reader.at_eof():
                return b""
            chunk = await reader.read(size)
        except (asyncssh.Error, OSError):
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

    async def process_write(self, handle: ProcessHandle, data: bytes) -> None:
        """Write raw bytes to the process stdin."""
        if handle.closed or not data:
            return
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        try:
            process.stdin.write(bytes(data))
        except (asyncssh.Error, OSError, ValueError) as exc:
            raise RuntimeError(f"stream write failed: {exc}") from exc

    async def process_write_eof(self, handle: ProcessHandle) -> None:
        """Half-close the process stdin (graceful EOF)."""
        if handle.closed:
            return
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        try:
            process.stdin.write_eof()
        except (asyncssh.Error, OSError):
            pass

    async def process_wait(self, handle: ProcessHandle) -> int | None:
        """Wait for the remote process tree to exit; return exit code.

        Returns ``None`` when the handle was already closed or the exit
        status is unknown — never a bogus exit 0 for a closed handle.
        """
        if handle.closed:
            return None
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
        try:
            await process.wait_closed()
        except (asyncssh.Error, OSError):
            pass
        try:
            code = process.exit_status
        except (asyncssh.Error, OSError):
            code = None
        return int(code) if code is not None else None

    async def process_detach(self, handle: ProcessHandle) -> None:
        """Close only the existing SSH channel, never exec a replacement guest."""
        handle.handle.close()
        with contextlib.suppress(asyncio.TimeoutError, asyncssh.Error, OSError):
            await asyncio.wait_for(handle.handle.wait_closed(), 5)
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
        control_path = handle.metadata.get("control_path")
        if control_path:
            await self.close_managed_process(handle.instance_id, control_path)
        if handle.closed:
            return True if control_path else None
        handle.closed = True
        process: asyncssh.SSHClientProcess = handle.handle  # type: ignore[assignment]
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
        try:
            process.stdin.write_eof()
        except (asyncssh.Error, OSError):
            pass
        try:
            await asyncio.wait_for(process.wait_closed(), timeout=5)
            exited_early = True
        except (asyncio.TimeoutError, asyncssh.Error, OSError):
            exited_early = False
        if pidfile and not control_path:
            await self._kill_stream_tree(handle.instance_id, pidfile)
        try:
            process.close()
        except (asyncssh.Error, OSError):
            pass
        if not exited_early:
            # Single bounded grace wait after close(); never a second
            # unbounded wait — close() already tore the channel down.
            try:
                await asyncio.wait_for(process.wait_closed(), timeout=5)
            except (asyncio.TimeoutError, asyncssh.Error, OSError):
                pass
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
        return True if control_path else None

    async def put_archive(self, instance_id: str, path: str, data: bytes) -> None:
        """Upload a tar archive to the VM and extract it at the given path."""
        ssh = await self._get_ssh(instance_id)
        quoted_path = shlex.quote(path)
        # Ensure target directory exists
        await ssh.run(
            await self._guest_command(instance_id, f"mkdir -p {quoted_path}"),
            check=True,
        )
        # Upload and extract via stdin pipe
        # encoding=None is required to write raw bytes (binary mode)
        process = await ssh.create_process(
            await self._guest_command(instance_id, f"tar xf - -C {quoted_path}"),
            stdin=asyncssh.PIPE,
            encoding=None,
        )
        process.stdin.write(data)
        process.stdin.write_eof()
        await process.wait()
