"""Tests for the secure stream wrapper argv builder (no shell interpolation)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import unittest
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from src.runtime.guest_paths import guest_temp_path
from src.runtime.stream_wrapper import (
    shell_quote_argv,
    stream_wrapper_argv,
    stream_wrapper_prefix,
)


class StreamWrapperTests(unittest.TestCase):
    def test_prefix_is_static(self) -> None:
        prefix = stream_wrapper_prefix()
        assert prefix[0] == "sh"
        assert prefix[1] == "-c"
        assert prefix[3] == "opencuria-stream"
        assert "exec setsid --wait" in prefix[2]

    def test_wrapper_writes_pidfile_from_inner_setsid_process(self) -> None:
        """pidfile must reference the setsid session leader (GNU setsid
        may fork): ``echo $$`` runs in the inner shell *after* setsid."""
        body = stream_wrapper_prefix()[2]
        assert "exec setsid --wait sh -c" in body
        assert 'echo $$ > "$1"' in body
        # No user interpolation: the body is fully static.
        assert "--stdio" not in body

    def test_setsid_wait_keeps_stdio_attached(self) -> None:
        """``setsid --wait`` (not bare ``setsid``) keeps the direct child
        alive until the server exits: bare ``setsid`` forks on
        util-linux >= 2.35, the parent exits 0 immediately, and the
        transport sees EOF before the server ever speaks (MCP
        ``Connection closed``)."""
        body = stream_wrapper_prefix()[2]
        assert "setsid --wait" in body
        assert "exec setsid sh -c" not in body

    def test_command_appended_verbatim_as_positional_argv(self) -> None:
        evil = "x'; touch /tmp/pwned; echo '"
        argv = stream_wrapper_argv(
            guest_temp_path("pid"), "/workspace", {"A": "b"}, ["echo", evil, "a|b && c"]
        )
        # User values are never joined: they stay separate argv entries.
        assert "echo" in argv
        assert evil in argv
        assert "a|b && c" in argv
        # The wrapper body itself contains no user data.
        body = stream_wrapper_prefix()[2]
        assert evil not in body

    def test_empty_command_rejected(self) -> None:
        with pytest.raises(ValueError, match="command must not be empty"):
            stream_wrapper_argv(guest_temp_path("pid"), None, None, [])

    def test_shell_quote_argv_keeps_values_opaque(self) -> None:
        evil = "a'b\"c; rm -rf /"
        quoted = shell_quote_argv(["echo", evil])
        assert "'a'\"'\"'b\"c; rm -rf /'" in quoted


def _process_dead(pid: int) -> bool:
    """Whether *pid* is gone; a reaped-but-unwaited zombie counts as gone."""
    try:
        with open(f"/proc/{pid}/stat") as stat:
            state = stat.read().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        # Reading the stat of a process that exits meanwhile fails with ESRCH.
        return True
    if state == "Z":
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _read_pidfile(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except FileNotFoundError:
        return None
    return int(text) if text.isdigit() else None


async def _poll(check: Callable[[], Awaitable[bool]], timeout: float = 10) -> bool:
    """Poll *check* every 50 ms until it holds or *timeout* passes."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.05)
    return False


async def test_wrapper_pidfile_matches_session_leader_and_killable(
    tmp_path: Path,
) -> None:
    """Real local subprocess: pidfile = session-leader PID/PGID, killable."""
    pidfile = tmp_path / "stream-test.pid"
    argv = stream_wrapper_argv(
        str(pidfile),
        str(tmp_path),
        {"STREAM_TEST": "ok"},
        ["sh", "-c", "echo started; exec sleep 60"],
    )
    process = await asyncio.create_subprocess_exec(
        *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:

        async def pid_written() -> bool:
            return await asyncio.to_thread(_read_pidfile, pidfile) is not None

        assert await _poll(pid_written), "pidfile was never written"
        pid = _read_pidfile(pidfile)
        assert pid is not None
        # PID must be alive and lead its own session/process group
        # (setsid session leader), even though GNU setsid forked.
        assert os.getpgid(pid) == pid
        assert os.getsid(pid) == pid

        async def tree_dead() -> bool:
            # setsid --wait exits only after the leader, so a finished direct
            # child means the leader is gone too.
            return process.returncode is not None or await asyncio.to_thread(
                _process_dead, pid
            )

        # The whole tree dies via process-group TERM.
        os.killpg(pid, signal.SIGTERM)
        if not await _poll(tree_dead):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(pid, signal.SIGKILL)
            pytest.fail("stream process group did not die on TERM")
    finally:
        try:
            await asyncio.wait_for(process.communicate(), 10)
        except asyncio.TimeoutError:
            process.kill()
            await process.communicate()
