"""Managed processes over a real SSH transport: attached, cut off and ended."""

from __future__ import annotations

import asyncio
import hashlib
import os
import signal
import sys
from collections.abc import AsyncIterator, Awaitable
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import MagicMock

import asyncssh
import libvirt
import pytest
from typing_extensions import override

from src.runtime.base import (
    CommandOutputLimitError,
    GuestCommand,
    GuestLifecycleChangedError,
    ProcessHandle,
    PtyHandle,
    PtyLaunch,
    RuntimeStatus,
)
from src.runtime.broker_client import WRITE_SIZE
from src.runtime.guest_paths import guest_control_path
from src.runtime.managed_process import (
    OutputPositions,
    ProcessExistsError,
    ProcessGoneError,
    ProcessLaunch,
    ProcessOutput,
    ProcessState,
)
from src.runtime.qemu import guest_process
from src.runtime.qemu.guest_os import WINDOWS
from src.runtime.qemu.ssh import QemuSSH
from tests.support.guest import current_token, is_running, kill, pid_of
from tests.support.ssh_guest import SshGuest, SshRuntime, ssh_guest
from tests.support.waiting import eventually

SLEEP = ["sleep", "60"]
T = TypeVar("T")


@pytest.fixture
async def guest() -> AsyncIterator[SshGuest]:
    """Return a guest's SSH server."""
    async with ssh_guest() as server:
        yield server


@pytest.fixture
async def runtime(guest: SshGuest) -> AsyncIterator[SshRuntime]:
    """Return a runtime that is connected to the guest."""
    runtime = SshRuntime(guest)
    yield runtime
    await runtime.close()


async def soon(awaitable: Awaitable[T]) -> T:
    """Return what *awaitable* gives, within the time a test may wait for it."""
    return await asyncio.wait_for(awaitable, 15)


def control(name: str = "process") -> str:
    return guest_control_path(name)


async def spawn(
    runtime: SshRuntime, command: list[str], name: str = "process", **launch
) -> ProcessHandle:
    return await runtime.spawn_process(
        "guest", ProcessLaunch(command, control_path=control(name), **launch)
    )


async def read_all(
    runtime: SshRuntime, handle: ProcessHandle, stream: str = "stdout"
) -> bytes:
    """Return the rest of a stream and confirm it."""
    output = b""
    while piece := await soon(runtime.process_read(handle, stream)):
        output += piece
    return output


async def read_until(
    runtime: SshRuntime, handle: ProcessHandle, wanted: bytes
) -> bytes:
    output = b""
    while wanted not in output:
        output += await soon(runtime.process_read(handle))
    return output


# --- Start and attach -----------------------------------------------------------------


async def test_a_process_is_served_over_the_transport_without_a_guest_process(
    runtime: SshRuntime, guest: SshGuest
) -> None:
    handle = await spawn(runtime, ["sh", "-c", "cat; echo end >&2; exit 3"])

    await runtime.process_write(handle, b"question\n")
    assert await read_until(runtime, handle, b"question\n") == b"question\n"
    assert guest.sockets == [f"{control()}/socket"]
    await eventually(lambda: not guest.sessions)
    await runtime.process_write_eof(handle)

    assert await read_all(runtime, handle, "stderr") == b"end\n"
    assert await read_all(runtime, handle) == b""
    assert await runtime.process_wait(handle) == 3
    broker = pid_of(Path(control()))
    await runtime.process_release(handle)
    await eventually(lambda: not is_running(broker))


@pytest.mark.parametrize("system", ["linux", WINDOWS])
async def test_a_server_that_opens_no_sockets_gets_a_relay(
    guest: SshGuest, system: str
) -> None:
    guest.streamlocal = False
    runtime = SshRuntime(guest, system)
    handle = await spawn(runtime, ["cat"])
    data = b"0123456789abcdef" * 64 * 1024

    writing = asyncio.create_task(runtime.process_write(handle, data))
    received = b""
    while len(received) < len(data):
        received += await runtime.process_read(handle)
    await writing

    assert received == data
    assert guest.sockets == ([f"{control()}/socket"] if system == "linux" else [])
    assert await runtime.process_close(handle) is True
    await runtime.close()


async def test_a_second_runtime_continues_where_the_first_one_confirmed(
    guest: SshGuest, runtime: SshRuntime
) -> None:
    first = SshRuntime(guest)
    handle = await spawn(first, ["sh", "-c", "printf 'ab'; read line; echo $line"])
    piece = await first.process_output(handle, size=1)
    assert (piece.position, piece.data) == (0, b"a")
    first.process_ack(handle, "stdout", 1)
    await first.process_detach(handle)
    await first.close()

    again = await runtime.attach_process("guest", control(), OutputPositions(1, 0))
    assert await runtime.process_read(again) == b"b"
    await runtime.process_write(again, b"more\n")

    assert await read_all(runtime, again) == b"more\n"
    assert await runtime.process_wait(again) == 0


@pytest.mark.parametrize(
    ("launch", "error", "message"),
    [
        ({"command": ["/no"]}, RuntimeError, r"\(program: No such file or directory\)"),
        ({"workdir": "/no"}, RuntimeError, r"\(working directory: No such file"),
        (
            {"expected_token": {"boot_id": "other", "init_starttime": "1"}},
            GuestLifecycleChangedError,
            "restarted",
        ),
        ({"command": []}, ValueError, "non-empty argv"),
        ({"command": ["a\x00b"]}, ValueError, "NUL"),
        ({"env": {"NAME": "a\x00b"}}, ValueError, "The value of NAME contains a NUL"),
        ({"env": {"NAME": "\ud800"}}, ValueError, "is not valid text"),
    ],
)
async def test_a_refused_start_says_why(
    runtime: SshRuntime,
    launch: dict[str, Any],
    error: type[Exception],
    message: str,
) -> None:
    launch = {"command": SLEEP, "control_path": control(), **launch}
    with pytest.raises(error, match=message):
        await runtime.spawn_process("guest", ProcessLaunch(**launch))


async def test_a_path_has_one_start_for_good(runtime: SshRuntime) -> None:
    handle = await spawn(runtime, SLEEP)
    with pytest.raises(ProcessExistsError):
        await spawn(runtime, SLEEP)
    assert await runtime.process_close(handle) is True
    assert await runtime.close_managed_process("guest", control("never")) is True

    for name in ("process", "never"):
        with pytest.raises(ProcessGoneError) as refusal:
            await spawn(runtime, SLEEP, name)
        assert refusal.value.state == ProcessState("closed")


@pytest.mark.parametrize("answer", [b"", b"no json\n", b"[]\n", b'{"ok": 1}\n'])
def test_a_guest_that_does_not_answer_did_not_start_it(answer: bytes) -> None:
    with pytest.raises(RuntimeError, match="could not start"):
        guest_process._check_started(answer)


async def test_the_boot_is_asked_for_once_per_transport(
    runtime: SshRuntime, guest: SshGuest
) -> None:
    assert await runtime.probe_managed_token("guest") == current_token()
    assert await runtime.probe_managed_token("guest") == current_token()
    assert len(guest.commands) == 1

    guest.disconnect()
    assert runtime.transport is not None
    await runtime.transport.wait_closed()
    assert await runtime.probe_managed_token("guest") == current_token()
    assert len(guest.commands) == 2


async def test_a_process_that_never_started_cannot_be_attached(
    runtime: SshRuntime,
) -> None:
    with pytest.raises(ProcessGoneError) as refusal:
        await runtime.attach_process("guest", control())
    assert refusal.value.state == ProcessState("absent")


# --- Lost connections -----------------------------------------------------------------


@pytest.mark.parametrize("streamlocal", [True, False])
async def test_no_byte_is_lost_or_doubled_by_lost_connections(
    runtime: SshRuntime, guest: SshGuest, streamlocal: bool
) -> None:
    """Both directions carry data while the transport is cut again and again."""
    guest.streamlocal = streamlocal
    total = 16 * 1024 * 1024
    program = (
        "import hashlib, sys\n"
        "digest = hashlib.sha256()\n"
        "while data := sys.stdin.buffer.read1(65536):\n"
        "    digest.update(data)\n"
        "    sys.stdout.buffer.write(data)\n"
        "    sys.stdout.buffer.flush()\n"
        "sys.stderr.write(digest.hexdigest())\n"
    )
    handle = await spawn(runtime, [sys.executable, "-c", program])
    sent, received, size = hashlib.sha256(), hashlib.sha256(), 0

    async def write() -> None:
        piece = bytes(range(256)) * 4 * 1024
        for number in range(1, total // WRITE_SIZE + 1):
            data = number.to_bytes(4, "big") + piece[4:]
            sent.update(data)
            await runtime.process_write(handle, data, sequence=number)
            # Repeated by a caller that did not hear of its success.
            await runtime.process_write(handle, data, sequence=number)
        await runtime.process_write_eof(handle, sequence=total // WRITE_SIZE + 1)

    writing = asyncio.create_task(write())
    cuts = iter(range(3 * 1024 * 1024, total, 5 * 1024 * 1024))
    cut = next(cuts)
    while output := (await soon(runtime.process_output(handle))).data:
        received.update(output)
        size += len(output)
        runtime.process_ack(handle, "stdout", size)
        if size > cut:
            guest.disconnect()
            cut = next(cuts, total)
    await writing

    assert size == total
    assert received.hexdigest() == sent.hexdigest()
    assert (await read_all(runtime, handle, "stderr")).decode() == sent.hexdigest()
    assert await runtime.process_wait(handle) == 0


async def test_a_guest_that_was_switched_off_took_its_processes_along(
    runtime: SshRuntime, guest: SshGuest
) -> None:
    handle = await spawn(runtime, SLEEP)

    runtime.status = "stopped"
    await guest.stop()

    assert await soon(runtime.process_wait(handle)) is None
    with pytest.raises(ProcessGoneError) as refusal:
        await runtime.attach_process("guest", control())
    assert refusal.value.state == ProcessState("gone")


async def test_an_unreachable_guest_is_not_taken_for_a_dead_one(
    runtime: SshRuntime, guest: SshGuest, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(instance_id: str) -> None:
        raise RuntimeError("libvirt is not reachable")

    handle = await spawn(runtime, ["cat"])
    await guest.stop()
    monkeypatch.setattr(runtime, "get_workspace_status", fail)
    with pytest.raises(OSError, match="not reachable"):
        await runtime.attach_process("guest", control())

    await guest.start()
    await soon(runtime.process_write(handle, b"back\n", sequence=1))
    assert await read_until(runtime, handle, b"back\n") == b"back\n"


class HypervisedRuntime(SshRuntime):
    """Asks the hypervisor for the guest's address, as the real one does."""

    def __init__(self, guest: SshGuest) -> None:
        super().__init__(guest)
        self._ssh_states = {}
        self.hypervisor = MagicMock()

    @override
    def _libvirt_conn(self) -> MagicMock:
        return self.hypervisor()

    @override
    async def _get_ssh(self, instance_id: str) -> asyncssh.SSHClientConnection:
        return await QemuSSH._get_ssh(self, instance_id)

    @override
    async def _dial_ssh(
        self, instance_id: str, state: object, generation: int, timeout: float
    ) -> asyncssh.SSHClientConnection:
        await self._get_vm_ip(instance_id)
        self.transport = await self.guest.connect()
        return self.transport

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        self._libvirt_conn()
        return await super().get_workspace_status(instance_id)


async def test_a_process_outlives_a_hypervisor_that_is_away_for_a_moment(
    guest: SshGuest,
) -> None:
    """An update restarts it; what runs in the guest never notices."""
    runtime = HypervisedRuntime(guest)
    network = runtime.hypervisor().networkLookupByName().XMLDesc
    network.return_value = "<network><ip address='127.0.0.0'/></network>"
    handle = await spawn(runtime, ["cat"])

    away = libvirt.libvirtError("Failed to connect socket")
    runtime.hypervisor.side_effect = away
    asked = runtime.hypervisor.call_count
    guest.disconnect()
    await eventually(lambda: runtime.hypervisor.call_count >= asked + 4)
    runtime.hypervisor.side_effect = None

    await soon(runtime.process_write(handle, b"back\n", sequence=1))
    assert await read_until(runtime, handle, b"back\n") == b"back\n"
    assert await runtime.process_close(handle) is True
    await runtime.close()


async def test_a_killed_broker_is_known_as_lost(runtime: SshRuntime) -> None:
    handle = await spawn(runtime, SLEEP)

    kill(pid_of(Path(control())))

    assert await soon(runtime.process_wait(handle)) is None
    assert await runtime.process_state("guest", control()) == ProcessState("lost")
    with pytest.raises(RuntimeError, match="stream write failed"):
        await runtime.process_write(handle, b"x", sequence=1)
    assert await runtime.close_managed_process("guest", control()) is True


# --- Input ----------------------------------------------------------------------------


async def test_input_to_a_process_that_does_not_read_keeps_nobody_waiting(
    runtime: SshRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guest_process, "_INPUT_TIMEOUT", 0.2)
    handle = await spawn(runtime, ["sh", "-c", "read line; cat | sha256sum"])
    data = b"x" * (6 * 1024 * 1024)

    await soon(runtime.process_write(handle, data))
    await runtime.process_write(handle, b"\n")
    await runtime.process_write_eof(handle)

    assert len(await read_all(runtime, handle)) == 68
    assert await runtime.process_wait(handle) == 0


async def test_input_after_the_end_is_dropped_or_refused(runtime: SshRuntime) -> None:
    handle = await spawn(runtime, ["true"])
    assert await runtime.process_wait(handle) == 0

    with pytest.raises(RuntimeError, match="stream write failed"):
        await runtime.process_write(handle, b"x")
    await runtime.process_write_eof(handle)
    await runtime.process_release(handle)
    await runtime.process_write(handle, b"x")
    assert await runtime.process_read(handle) == b""


# --- Commands -------------------------------------------------------------------------


@pytest.mark.parametrize("streamlocal", [True, False])
async def test_a_commands_result_is_there_for_the_next_runner(
    runtime: SshRuntime, guest: SshGuest, streamlocal: bool
) -> None:
    guest.streamlocal = streamlocal
    first = SshRuntime(guest)
    script = "echo out; echo err >&2; sleep 0.3; echo $NAME; exit 4"
    command = GuestCommand(["sh", "-c", script], 100, "/", {"NAME": "later"})
    handle = await first.start_command("guest", command, control())
    await first.process_detach(handle)
    await first.close()

    again = await runtime.attach_process("guest", control())
    assert await runtime.command_result(again, 100) == (4, "out\nlater\nerr\n")
    more = await runtime.attach_process("guest", control())
    assert await runtime.command_result(more, 100) == (4, "out\nlater\nerr\n")
    await runtime.process_release(more)

    state = await runtime.process_state("guest", control())
    assert state.status == "absent", "nothing of it stays in the guest"
    with pytest.raises(ProcessGoneError):
        await runtime.attach_process("guest", control())


async def test_a_result_outlives_a_transport_that_ends_while_it_is_asked_for(
    runtime: SshRuntime, guest: SshGuest
) -> None:
    command = GuestCommand(["sh", "-c", "echo out; exit 4"], 100)
    handle = await runtime.start_command("guest", command, control())
    assert await runtime.process_wait(handle) == 4
    await runtime.process_detach(handle)
    assert (await runtime.process_state("guest", control())).status == "ended"

    guest.cuts_at_socket = 1
    # Not a proof that the process is gone, so the caller asks again.
    with pytest.raises(ConnectionError):
        await soon(runtime.attach_process("guest", control()))
    again = await soon(runtime.attach_process("guest", control()))

    assert await runtime.command_result(again, 100) == (4, "out\n")
    await runtime.process_release(again)


async def test_a_command_that_says_too_much_is_ended_by_a_close(
    runtime: SshRuntime,
) -> None:
    command = GuestCommand(["yes"], 1000)
    handle = await runtime.start_command("guest", command, control())

    with pytest.raises(CommandOutputLimitError):
        await runtime.command_result(handle, 1000)

    assert await runtime.process_close(handle) is True


NOISE = "echo welcome; echo warning >&2; set -x"


@pytest.mark.parametrize("system", ["linux", WINDOWS])
async def test_what_the_login_shell_prints_is_nobodys_output(
    guest: SshGuest, system: str
) -> None:
    """A ``.bashrc`` that prints something must not make a guest unusable."""
    guest.profile = NOISE
    runtime = SshRuntime(guest, system)

    handle = await spawn(runtime, ["cat"])
    await runtime.process_write(handle, b"managed\n")
    assert await read_until(runtime, handle, b"managed\n") == b"managed\n"
    assert await runtime.close_managed_process("guest", control()) is True
    state = await runtime.process_state("guest", control())
    assert state.status in ("closed", "ended")

    answer = await runtime.exec_with_input("guest", ["cat"], b"in", max_output=1024)
    assert answer == (0, "in", "")
    command = GuestCommand(["echo", "output"], max_output=1024)
    assert await runtime._run_command("guest", command) == (0, "output\n")

    unmanaged = await runtime.spawn_process("guest", ProcessLaunch(["cat"]))
    await runtime.process_write(unmanaged, b"unmanaged")
    await runtime.process_write_eof(unmanaged)
    assert await read_all(runtime, unmanaged) == b"unmanaged"
    await runtime.close()


@pytest.mark.parametrize("content", [b"in", b"", b"x" * 200_000])
async def test_input_ends_where_it_was_announced(
    guest: SshGuest, content: bytes
) -> None:
    """Windows' SSH server loses the end of an input now and then."""
    guest.loses_eof = True
    runtime = SshRuntime(guest, WINDOWS)

    answer = runtime.exec_with_input("guest", ["wc", "-c"], content, max_output=1024)

    assert await soon(answer) == (0, f"{len(content)}\n", "")
    # Longer than Windows' SSH server takes: it travels as a script.
    command = GuestCommand(["printf", "%.3s", "y" * 9000], max_output=1024)
    assert await soon(runtime._run_command("guest", command)) == (0, "yyy")
    await runtime.close()


async def test_a_login_shell_that_ends_before_the_command_is_an_error(
    guest: SshGuest, runtime: SshRuntime
) -> None:
    guest.profile = "echo no; exit 0"

    with pytest.raises(RuntimeError, match="login shell did not run"):
        await spawn(runtime, SLEEP)
    command = GuestCommand(["true"], max_output=1024)
    with pytest.raises(RuntimeError, match="login shell did not run"):
        await runtime._run_command("guest", command)
    unmanaged = await runtime.spawn_process("guest", ProcessLaunch(SLEEP))
    assert await read_all(runtime, unmanaged) == b""


async def test_a_command_whose_guest_was_lost_has_no_result(
    runtime: SshRuntime,
) -> None:
    handle = await runtime.start_command("guest", GuestCommand(SLEEP, 10), control())
    kill(pid_of(Path(control())))

    with pytest.raises(RuntimeError, match="result is lost"):
        await runtime.command_result(handle, 10)


# --- Close ----------------------------------------------------------------------------


async def test_a_close_ends_the_group_with_and_without_an_attached_client(
    runtime: SshRuntime, guest: SshGuest
) -> None:
    command = ["sh", "-c", "sleep 60 & echo $!; wait"]
    handle = await spawn(runtime, command)
    descendant = int(await read_until(runtime, handle, b"\n"))
    before = len(guest.commands)
    assert await runtime.process_close(handle) is True
    assert not is_running(descendant)
    # The attached broker did it.
    assert len(guest.commands) == before

    other = await spawn(runtime, command, "other")
    descendant = int(await read_until(runtime, other, b"\n"))
    await runtime.process_detach(other)
    del other
    assert await runtime.close_managed_process("guest", control("other")) is True
    assert not is_running(descendant)


async def test_a_broker_that_does_not_answer_is_closed_by_a_command(
    runtime: SshRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guest_process, "_TERMINATE_TIMEOUT", 0.0)
    handle = await spawn(runtime, SLEEP)
    pid = pid_of(Path(control()))

    assert await runtime.process_close(handle) is True

    assert not is_running(pid)


async def test_a_broker_that_needs_too_long_loses_its_client(
    runtime: SshRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody reads its output any more: it must not pile up in the runner."""
    monkeypatch.setattr(guest_process, "_TERMINATE_TIMEOUT", 0.1)
    handle = await spawn(runtime, SLEEP)
    broker = pid_of(Path(control()))
    os.kill(broker, signal.SIGSTOP)

    closing = asyncio.create_task(runtime.close_managed_process("guest", control()))

    assert await soon(runtime.process_wait(handle)) is None
    os.kill(broker, signal.SIGCONT)
    assert await soon(closing) is True


async def test_an_unmanaged_handle_is_not_one_of_a_broker(runtime: SshRuntime) -> None:
    with pytest.raises(TypeError, match="managed process"):
        await runtime.process_output(ProcessHandle("guest", object()))


async def test_streams_without_a_control_path_live_with_their_session(
    runtime: SshRuntime,
) -> None:
    handle = await runtime.spawn_process("guest", ProcessLaunch(["cat"], env={}))

    await runtime.process_write(handle, b"echo\n")
    assert await runtime.process_read(handle) == b"echo\n"
    await runtime.process_write_eof(handle)
    assert await runtime.process_wait(handle) == 0
    await runtime.process_detach(handle)


# --- Terminals ------------------------------------------------------------------------


async def screen(runtime: SshRuntime, handle: PtyHandle, wanted: bytes) -> bytes:
    """Return what a terminal shows until *wanted* is there."""
    output = b""
    while wanted not in output:
        output += (await soon(runtime.pty_output(handle))).data
    return output


@pytest.mark.parametrize("system", ["linux", WINDOWS])
async def test_a_terminal_outlives_the_runtime_that_opened_it(
    guest: SshGuest, tmp_path: Path, system: str
) -> None:
    first = SshRuntime(guest, system)
    launch = PtyLaunch(
        control(),
        cols=90,
        rows=20,
        command=["/bin/bash", "--norc", "--noprofile"],
        workdir=str(tmp_path),
        env={"PS1": "$ ", "GREETING": "hello"},
    )
    terminal = await first.exec_pty("guest", launch)
    assert terminal.position == 0
    await first.pty_write(terminal, b"echo $GREETING-$((40+2)) $(pwd) $(stty size)\n")
    shown = await screen(first, terminal, b"20 90")
    assert f"hello-42 {tmp_path} 20 90".encode() in shown
    await first.pty_detach(terminal)
    await first.close()

    runtime = SshRuntime(guest, system)
    again = await runtime.attach_pty("guest", control())
    assert (await screen(runtime, again, b"20 90")).startswith(shown)
    await runtime.pty_resize(again, 100, 30)
    await runtime.pty_write(again, b"stty size\n")
    assert b"30 100" in await screen(runtime, again, b"30 100")
    shell = pid_of(Path(control()), "child")
    assert await runtime.pty_close(again)

    while (await soon(runtime.pty_output(again))).data:
        """What it showed last is still there."""
    assert not is_running(shell)
    await runtime.close()


async def test_a_terminal_shows_only_what_is_new(runtime: SshRuntime) -> None:
    command = ["sh", "-c", "echo one; read x"]
    launch = PtyLaunch(control(), command=command, workdir="/")
    terminal = await runtime.exec_pty("guest", launch)
    output = await soon(runtime.pty_output(terminal, 3))
    assert output == ProcessOutput(0, b"one")
    await runtime.pty_detach(terminal)

    again = await runtime.attach_pty("guest", control(), 3)
    assert again.position == 3
    await runtime.pty_write(again, b"two\n")

    assert (await screen(runtime, again, b"two")).startswith(b"\r\n")
    assert await runtime.pty_close(again)


async def test_a_terminal_that_was_closed_leaves_no_records(
    runtime: SshRuntime, guest_control_root: Path
) -> None:
    terminal = await runtime.exec_pty("guest", PtyLaunch(control(), workdir="/"))
    assert Path(control()).name in os.listdir(guest_control_root)

    assert await runtime.pty_close(terminal)

    assert set(os.listdir(guest_control_root)) <= {"pruned"}


async def test_who_knows_the_path_ends_a_terminal_that_nobody_could_attach_to(
    runtime: SshRuntime, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object, **__: object) -> None:
        raise ConnectionError("lost at the worst moment")

    launch = PtyLaunch(control(), workdir="/")
    monkeypatch.setattr(runtime, "_attach", fail)
    with pytest.raises(ConnectionError, match="worst moment"):
        await runtime.exec_pty("guest", launch)
    pid = pid_of(Path(control()))

    assert await runtime.close_managed_process("guest", control())
    assert not is_running(pid)
    with pytest.raises(ProcessGoneError, match="closed"):
        await runtime.exec_pty("guest", launch)


async def test_a_terminal_whose_end_is_not_proven_can_still_be_ended(
    runtime: SshRuntime, guest: SshGuest, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guest_process, "_HANG_UP_TIMEOUT", 0.0)
    launch = PtyLaunch(control(), command=SLEEP, workdir="/")
    terminal = await runtime.exec_pty("guest", launch)
    pid = pid_of(Path(control()))
    await guest.stop()

    assert not await runtime.pty_close(terminal)

    assert is_running(pid)
    await guest.start()
    assert await runtime.close_managed_process("guest", control())
    assert not is_running(pid)
