import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock

import asyncssh
import pytest

from src.runtime.base import ProcessHandle
from src.runtime.qemu.guest_exec import QemuGuestExec
from src.runtime.qemu.runtime import QemuRuntime


class _Lines:
    def __init__(self, *lines: str) -> None:
        self._lines = iter(lines)

    def __aiter__(self) -> AsyncIterator[str]:
        return self

    async def __anext__(self) -> str:
        try:
            return next(self._lines)
        except StopIteration:
            raise StopAsyncIteration from None


class _ExitStatus:
    def __init__(self, status: int | Exception | None, **attributes: object) -> None:
        self._status = status
        for name, value in attributes.items():
            setattr(self, name, value)

    @property
    def exit_status(self) -> int | None:
        if isinstance(self._status, Exception):
            raise self._status
        return self._status


def _guest_process(status: int | Exception | None, **attributes: object) -> MagicMock:
    """An SSH process double whose exit status is known, unknown or unreadable."""
    process = MagicMock(spec=asyncssh.SSHClientProcess, **attributes)
    type(process).exit_status = (
        PropertyMock(side_effect=status)
        if isinstance(status, Exception)
        else PropertyMock(return_value=status)
    )
    return process


def _runtime_with_ssh(ssh: SimpleNamespace) -> QemuRuntime:
    runtime = object.__new__(QemuRuntime)
    runtime._get_ssh = AsyncMock(return_value=ssh)
    return runtime


def _ssh_opened(runtime: QemuGuestExec) -> AsyncMock:
    """The mocked ``_get_ssh`` of a runtime from :func:`_runtime_with_ssh`."""
    opened = vars(runtime)["_get_ssh"]
    assert isinstance(opened, AsyncMock)
    return opened


@pytest.mark.parametrize("exit_status", [0, 19])
async def test_process_wait_preserves_known_exit_status(exit_status: int) -> None:
    process = _guest_process(exit_status, wait_closed=AsyncMock())
    runtime = object.__new__(QemuRuntime)

    assert await runtime.process_wait(ProcessHandle("vm", process)) == exit_status
    process.wait_closed.assert_awaited_once()


async def test_process_wait_returns_none_for_missing_exit_status() -> None:
    process = _guest_process(None, wait_closed=AsyncMock())
    runtime = object.__new__(QemuRuntime)

    assert await runtime.process_wait(ProcessHandle("vm", process)) is None


@pytest.mark.parametrize(
    "status_error",
    [asyncssh.Error(1, "status unavailable"), OSError("status unavailable")],
)
async def test_process_wait_returns_none_when_exit_status_cannot_be_read(
    status_error: Exception,
) -> None:
    process = _guest_process(status_error, wait_closed=AsyncMock())
    runtime = object.__new__(QemuRuntime)

    assert await runtime.process_wait(ProcessHandle("vm", process)) is None


@pytest.mark.parametrize(
    ("wait_error", "exit_status"),
    [
        (asyncssh.Error(1, "channel lost"), 0),
        (OSError("channel lost"), 12),
    ],
)
async def test_process_wait_keeps_known_status_after_wait_error(
    wait_error: Exception, exit_status: int
) -> None:
    process = _guest_process(exit_status, wait_closed=AsyncMock(side_effect=wait_error))
    runtime = object.__new__(QemuRuntime)

    assert await runtime.process_wait(ProcessHandle("vm", process)) == exit_status


async def test_process_wait_returns_none_for_closed_handle_without_waiting() -> None:
    process = _guest_process(0, wait_closed=AsyncMock())
    handle = ProcessHandle("vm", process)
    handle.closed = True
    runtime = object.__new__(QemuRuntime)

    assert await runtime.process_wait(handle) is None
    process.wait_closed.assert_not_awaited()


@pytest.mark.parametrize(
    "wait_error",
    [asyncssh.Error(1, "channel lost"), OSError("channel lost")],
)
async def test_process_wait_swallows_transport_wait_error_and_returns_unknown(
    wait_error: Exception,
) -> None:
    process = _guest_process(None, wait_closed=AsyncMock(side_effect=wait_error))
    runtime = object.__new__(QemuRuntime)

    assert await runtime.process_wait(ProcessHandle("vm", process)) is None


async def test_process_wait_propagates_cancellation() -> None:
    process = _guest_process(
        None, wait_closed=AsyncMock(side_effect=asyncio.CancelledError())
    )
    runtime = object.__new__(QemuRuntime)

    with pytest.raises(asyncio.CancelledError):
        await runtime.process_wait(ProcessHandle("vm", process))


class _Reader:
    def __init__(self, *chunks: bytes) -> None:
        self._chunks = list(chunks)

    async def read(self, size: int) -> bytes:
        return self._chunks.pop(0)[:size] if self._chunks else b""

    async def readuntil(self, separator: bytes) -> bytes:
        """Return the mark that the runner's command prints first."""
        return separator


def _exec_process(
    status: int | Exception | None, stdout: bytes = b"", stderr: bytes = b""
) -> _ExitStatus:
    return _ExitStatus(
        status,
        stdin=SimpleNamespace(write_eof=lambda: None),
        stdout=_Reader(stdout),
        stderr=_Reader(stderr),
        wait_closed=AsyncMock(),
        close=lambda: None,
    )


@pytest.mark.parametrize(
    "unknown_status",
    [None, asyncssh.Error(1, "status unavailable"), OSError("status unavailable")],
)
async def test_exec_command_wait_rejects_unknown_exit_without_replaying(
    unknown_status: int | Exception | None,
) -> None:
    ssh = SimpleNamespace(
        create_process=AsyncMock(return_value=_exec_process(unknown_status))
    )
    runtime = _runtime_with_ssh(ssh)

    with pytest.raises(RuntimeError, match="exit status is unknown"):
        await runtime.exec_command_wait("vm", ["echo", "test"], max_output=1024)

    _ssh_opened(runtime).assert_awaited_once_with("vm")
    ssh.create_process.assert_awaited_once()


@pytest.mark.parametrize("exit_status", [0, 17])
async def test_exec_command_wait_preserves_known_exit_status(exit_status: int) -> None:
    process = _exec_process(exit_status, b"stdout", b"std\xfferr")
    ssh = SimpleNamespace(create_process=AsyncMock(return_value=process))
    runtime = _runtime_with_ssh(ssh)

    result = await runtime.exec_command_wait("vm", ["command"], max_output=1024)

    assert result == (exit_status, "stdoutstd\ufffderr")
    ssh.create_process.assert_awaited_once()


@pytest.mark.parametrize(
    "unknown_status",
    [None, asyncssh.Error(1, "status unavailable"), OSError("status unavailable")],
)
async def test_stream_ssh_process_rejects_unknown_exit_without_replaying(
    unknown_status: int | Exception | None,
) -> None:
    close = MagicMock()
    process = _ExitStatus(
        unknown_status,
        stdout=_Lines("output\n"),
        wait_closed=AsyncMock(),
        close=close,
    )
    ssh = SimpleNamespace(create_process=AsyncMock(return_value=process))
    runtime = _runtime_with_ssh(ssh)

    with pytest.raises(RuntimeError, match="exit status is unknown"):
        await runtime._stream_ssh_process("vm", "echo test", None)

    _ssh_opened(runtime).assert_awaited_once_with("vm")
    ssh.create_process.assert_awaited_once()
    close.assert_called_once_with()


async def test_stream_ssh_process_keeps_nonzero_runtime_error() -> None:
    process = SimpleNamespace(
        stdout=_Lines("output\n"),
        wait_closed=AsyncMock(),
        exit_status=17,
        close=MagicMock(),
    )
    ssh = SimpleNamespace(create_process=AsyncMock(return_value=process))
    runtime = _runtime_with_ssh(ssh)

    with pytest.raises(RuntimeError, match="exit code 17"):
        await runtime._stream_ssh_process("vm", "false", None)

    ssh.create_process.assert_awaited_once()
    process.close.assert_called_once_with()


def _runtime_that_kills(kill: AsyncMock) -> QemuRuntime:
    """A runtime of a Linux guest that opens the process *kill* returns."""
    runtime = _runtime_with_ssh(SimpleNamespace(create_process=kill))
    runtime._guest_command = AsyncMock(side_effect=lambda _instance, command: command)
    return runtime


async def test_closing_a_stream_kills_what_the_lost_link_left_behind() -> None:
    lost = asyncssh.ConnectionLost("link lost")
    process = _guest_process(lost, wait_closed=AsyncMock(side_effect=lost))
    killer = SimpleNamespace(wait_closed=AsyncMock(), close=MagicMock())
    kill = AsyncMock(return_value=killer)
    handle = ProcessHandle("vm", process, metadata={"pidfile": "/run/stream.pid"})

    runtime = _runtime_that_kills(kill)

    await runtime.process_close(handle)

    kill.assert_awaited_once_with(runtime._build_stream_kill_command("/run/stream.pid"))
    killer.wait_closed.assert_awaited_once_with()
    killer.close.assert_called_once_with()
    process.close.assert_called_once_with()


async def test_a_kill_that_fails_does_not_keep_a_stream_open() -> None:
    process = _guest_process(0, wait_closed=AsyncMock())
    kill = AsyncMock(side_effect=asyncssh.ConnectionLost("link lost"))
    handle = ProcessHandle("vm", process, metadata={"pidfile": "/run/stream.pid"})
    runtime = _runtime_that_kills(kill)

    await runtime.process_close(handle)
    await runtime.process_close(handle)

    # Closed once, whatever became of its processes.
    kill.assert_awaited_once()
    process.close.assert_called_once_with()
