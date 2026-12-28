"""The guest launcher: starts, closes and states of real processes."""

from __future__ import annotations

import asyncio
import errno
import functools
import io
import json
import os
import re
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any
from unittest import mock

import pytest

from src.runtime import guest_broker, guest_launcher
from src.runtime.managed_process import ProcessLaunch, ProcessState
from tests.support.guest import (
    LocalGuest,
    RawClient,
    Reply,
    attach_client,
    close_process,
    current_token,
    documents,
    identity_of,
    is_running,
    kill,
    output_of,
    pid_of,
    process_state,
    refusal,
    start_process,
)
from tests.support.waiting import eventually, wait_until

REFUSED = guest_launcher.REFUSED
SLEEP = ["sleep", "60"]


# --- Start ----------------------------------------------------------------------------


def test_a_start_records_who_holds_the_process(guest: LocalGuest) -> None:
    control = guest.start(SLEEP)
    identity = identity_of(control)
    broker, child = pid_of(control), pid_of(control, "child")

    assert {**identity, **current_token()} == identity
    assert identity["pgid"] == identity["sid"] == broker == os.getsid(child)
    assert identity["broker"] == guest_broker.VERSION
    assert identity["terminal"] is False
    assert (control.stat().st_mode & 0o777, (control / "socket").stat().st_mode) == (
        0o700,
        0o140600,
    )
    assert guest.state(control) == ProcessState("running")


def test_a_process_starts_only_once(guest: LocalGuest) -> None:
    control = guest.start(SLEEP)
    broker = pid_of(control)

    again = guest.request(ProcessLaunch(["false"], control_path=str(control)))

    assert again == refusal("exists")
    assert is_running(broker)


def test_a_broker_and_its_process_leave_the_console_of_a_windows_session(
    guest: LocalGuest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """It ends with the SSH session; a native program could start no other then."""
    left = tmp_path / "left"
    kernel = mock.Mock()
    kernel.CDLL("kernel32.dll").FreeConsole = lambda: left.write_text(
        f"{os.getpid()} {os.getsid(0)}"
    )
    monkeypatch.setattr(guest_launcher, "WINDOWS", True)
    monkeypatch.setattr(guest_launcher, "import_module", {"ctypes": kernel}.get)

    # The process inherits what the broker has: that let go first.
    control = guest.start(["cat", str(left)])

    broker = pid_of(control)
    with RawClient(control) as client:
        client.attach()
        output = output_of(client.receive_until("exit")).decode()
    assert output == left.read_text() == f"{broker} {broker}"


@pytest.mark.parametrize("name", ["boot_id", "init_starttime"])
def test_a_start_for_another_boot_of_the_guest_is_refused(
    guest: LocalGuest, name: str
) -> None:
    control = guest.control()
    launch = ProcessLaunch(
        ["true"], control_path=str(control), expected_token={**guest.token, name: "1"}
    )

    assert guest.request(launch) == refusal("token")
    assert not control.exists()


@pytest.mark.parametrize(
    ("command", "launch", "reason"),
    [
        (["/no/such/program"], {}, "program: No such file or directory"),
        (["/etc/passwd"], {}, "program: Permission denied"),
        (["echo", "x" * 200_000], {}, "program: Argument list too long"),
        (["true"], {"workdir": "/etc/passwd"}, "working directory: Not a directory"),
    ],
)
def test_what_cannot_run_fails_the_start_and_says_why(
    guest: LocalGuest, command: list[str], launch: dict[str, Any], reason: str
) -> None:
    control = guest.control()

    reply = guest.request(ProcessLaunch(command, control_path=str(control), **launch))

    assert reply == refusal("spawn", reason)
    assert guest.state(control).status in ("closed", "ended")
    assert not is_running(pid_of(control))
    assert not is_running(pid_of(control, "child"))


async def test_a_guest_that_takes_no_files_says_so(guest: LocalGuest) -> None:
    (guest.root / "file").write_text("")
    launch = ProcessLaunch(["true"], control_path=str(guest.root / "file" / "process"))

    answer = await start_process(launch)

    assert answer == refusal("spawn", "guest: Not a directory").answer


@pytest.mark.parametrize(
    "document",
    [
        b"",
        (100).to_bytes(4, "big") + b"{}",
        (guest_launcher.LAUNCH_FRAME_LIMIT + 1).to_bytes(4, "big"),
        documents([], ["true"], ""),
        documents({}, "true", ""),
        documents({}, ["true"], 1),
        documents({"KEY": 1}, ["true"], ""),
        documents({}, ["true"])[:-1] + b"x" + documents(""),
    ],
)
def test_a_start_that_is_not_the_runners_is_refused(
    guest: LocalGuest, document: bytes
) -> None:
    config = {"kind": "stream", "expected_token": guest.token, "buffer": 1}

    reply = guest.launcher(
        str(guest.control()), "start", json.dumps(config), stdin=document
    )

    assert reply == refusal("config")


@pytest.mark.parametrize(
    "change", [{"kind": "other"}, {"kind": "terminal"}, {"kind": 1}, {"buffer": "1"}]
)
def test_an_incomplete_configuration_is_refused(
    guest: LocalGuest, change: dict[str, object]
) -> None:
    config = {"kind": "stream", "expected_token": guest.token, "buffer": 1, **change}

    reply = guest.launcher(
        str(guest.control()),
        "start",
        json.dumps(config),
        stdin=documents({}, ["true"], ""),
    )

    assert reply.code == REFUSED
    assert reply.answer["ok"] is False


def test_a_command_sees_its_session_and_a_stream_nothing_new(
    guest: LocalGuest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", "/home/guest")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    seen: dict[str, list[str]] = {}
    for kind in ("stream", "command"):
        control = guest.start(
            ["sh", "-c", 'echo "$PATH"; echo "$OWN"; pwd; umask; cat'],
            name=kind,
            kind=kind,
            env={"OWN": "a value"},
            workdir=str(tmp_path),
        )
        with RawClient(control) as client:
            client.attach()
            client.send("eof", seq=1)
            seen[kind] = output_of(client.receive_until("exit")).decode().splitlines()

    path = "/usr/bin:/bin"
    assert seen["stream"] == [path, "a value", str(tmp_path), "0077"]
    path = f"/home/guest/.local/bin:{path}"
    assert seen["command"] == [path, "a value", str(tmp_path), "0022"]


def test_a_process_inherits_nothing_but_its_streams(guest: LocalGuest) -> None:
    code = (
        "import os,signal; print(sorted(map(int, os.listdir('/proc/self/fd')))[:-1], "
        "[signal.getsignal(n).name for n in (signal.SIGPIPE, signal.SIGXFSZ)])"
    )
    program = [sys.executable, "-I", "-S", "-c", code]
    control = guest.start(["sh", "-c", 'exec "$@"', "sh", *program])

    with RawClient(control) as client:
        client.attach()
        output = output_of(client.receive_until("exit")).decode()

    # Python itself ignores both signals, whatever it was started with.
    assert output == "[0, 1, 2] ['SIG_IGN', 'SIG_IGN']\n"


def test_a_closed_pipe_ends_a_process_as_usual(guest: LocalGuest) -> None:
    control = guest.start(["bash", "-c", "yes | head -n 1; echo ${PIPESTATUS[0]}"])

    with RawClient(control) as client:
        client.attach()
        output = output_of(client.receive_until("exit"))

    assert output == b"y\n%d\n" % (128 + signal.SIGPIPE)


async def test_neither_argv_nor_environment_nor_records_show_a_secret(
    guest: LocalGuest,
) -> None:
    control = guest.control()
    launch = ProcessLaunch(
        ["sh", "-c", "sleep 60", "argument-secret"],
        control_path=str(control),
        env={"TOKEN": "environment-secret"},
    )

    assert await start_process(launch) == {"ok": True}

    broker = Path(f"/proc/{pid_of(control)}")
    environment = (broker / "environ").read_bytes()
    visible = (broker / "cmdline").read_bytes() + environment
    visible += b"".join((control / name).read_bytes() for name in ("identity", "lock"))
    assert b"secret" not in visible
    names = {entry.split(b"=")[0] for entry in environment.split(b"\0") if entry}
    limits = {b"MALLOC_MMAP_THRESHOLD_", b"MALLOC_TRIM_THRESHOLD_"}
    assert names <= {b"PATH", b"LC_ALL", *limits}
    assert await close_process(str(control)) == 0


async def test_a_broker_is_no_python_to_whoever_ends_those(guest: LocalGuest) -> None:
    """``pkill -9 python`` is how agents and people end what hangs."""
    launch = ProcessLaunch(SLEEP, control_path=str(guest.control()))

    assert await start_process(launch) == {"ok": True}

    broker = Path(f"/proc/{pid_of(guest.control())}")
    assert (broker / "comm").read_text() == "opencuria\n"
    assert b"python" not in (broker / "cmdline").read_bytes()


async def test_a_broker_gives_the_memory_of_much_output_back(guest: LocalGuest) -> None:
    """It may stay for days beside every process."""
    control = str(guest.control())
    program = "import os; [os.write(1, bytes(65536)) for _ in range(640)]; input()"
    launch = ProcessLaunch([sys.executable, "-c", program], control_path=control)
    assert await start_process(launch) == {"ok": True}
    client = await attach_client(control)
    position = 0
    while position < 640 * 65536:
        piece = await client.output("stdout", 65536)
        position = piece.position + len(piece.data)
        client.acknowledge("stdout", position)

    broker = Path(f"/proc/{pid_of(guest.control())}/smaps_rollup")
    # Without coverage or other extras of this host it is 3 MiB.
    await eventually(lambda: _private_kilobytes(broker) < 6 * 1024)
    await client.terminate()


def _private_kilobytes(rollup: Path) -> int:
    found = re.search(r"Private_Dirty: +(\d+) kB", rollup.read_text())
    assert found
    return int(found[1])


async def test_a_process_outlives_whoever_started_it(guest: LocalGuest) -> None:
    """With the interpreters, commands and sessions a guest really has."""
    control = guest.control()
    launch = ProcessLaunch(["sh", "-c", "echo $$; cat"], control_path=str(control))

    assert await start_process(launch) == {"ok": True}

    assert await process_state(str(control)) == ProcessState("running")
    broker = pid_of(control)
    assert os.getsid(broker) == broker != os.getsid(0)
    with RawClient(control) as client:
        client.attach()
        client.send("eof", seq=1)
        client.receive_until("exit")
        client.send("ack", exit=True)
        assert client.ended()
    assert (await process_state(str(control))).status == "ended"


# --- Close ----------------------------------------------------------------------------


def test_a_close_without_a_start_is_lasting(guest: LocalGuest) -> None:
    control = guest.control()

    assert guest.close(control) == 0
    assert guest.close(control) == 0

    assert guest.state(control) == ProcessState("closed")
    late = guest.request(ProcessLaunch(["true"], control_path=str(control)))
    assert late == refusal("closed")


def test_a_close_ends_broker_and_group(guest: LocalGuest) -> None:
    control = guest.start(["sh", "-c", "trap '' TERM; sleep 60 & sleep 60"])
    group = pid_of(control)
    assert wait_until(lambda: len(guest_launcher._members(group)) >= 3)

    assert guest.close(control) == 0

    assert not guest_launcher._members(group)
    assert sorted(path.name for path in control.iterdir()) == [
        "closed",
        "identity",
        "lock",
    ]
    assert guest.state(control) == ProcessState("closed")


@pytest.mark.parametrize("inherited", [signal.SIG_DFL, signal.SIG_IGN])
def test_a_close_hangs_up_a_terminal(
    guest: LocalGuest, inherited: signal.Handlers
) -> None:
    """Also when the launcher was started with the signal ignored (``nohup``)."""
    marker = guest.root / "hung-up"
    script = f"trap 'touch {marker}; exit' HUP; echo; while :; do sleep 0.01; done"
    before = signal.signal(signal.SIGHUP, inherited)
    try:
        control = guest.start(["sh", "-c", script], kind="terminal")
    finally:
        signal.signal(signal.SIGHUP, before)
    with RawClient(control) as client:
        client.attach()
        client.receive_until("output")

    assert guest.close(control) == 0

    assert marker.exists()
    assert not is_running(pid_of(control, "child"))


def test_a_close_kills_a_terminal_that_ignores_the_hangup(guest: LocalGuest) -> None:
    control = guest.start(
        ["sh", "-c", "trap '' HUP; echo; sleep 60; sleep 60"], kind="terminal"
    )
    with RawClient(control) as client:
        client.attach()
        client.receive_until("output")

    with mock.patch.object(guest_launcher, "HANGUP_GRACE", 0.1):
        assert guest.close(control) == 0

    assert not is_running(pid_of(control, "child"))


@pytest.mark.parametrize("kind", ["stream", "terminal"])
def test_a_close_finds_what_a_dead_broker_left(guest: LocalGuest, kind: str) -> None:
    control = guest.start(["sh", "-c", "trap '' HUP; sleep 60"], kind=kind)
    child = pid_of(control, "child")
    kill(pid_of(control))
    assert is_running(child)
    assert guest.state(control) == ProcessState("lost")

    with mock.patch.object(guest_launcher, "HANGUP_GRACE", 0.1):
        assert guest.close(control) == 0

    assert not is_running(child)


def test_a_close_finds_what_a_dead_broker_and_its_process_left(
    guest: LocalGuest,
) -> None:
    """Nobody else can have the group's number yet, so all of it is ours."""
    control = guest.start(["sh", "-c", "sleep 60 & exec sleep 60"])
    group = pid_of(control)
    assert wait_until(lambda: len(guest_launcher._members(group)) == 3)
    kill(group)
    kill(pid_of(control, "child"))
    assert len(guest_launcher._members(group)) == 1

    assert guest.close(control) == 0

    assert not guest_launcher._members(group)


@pytest.mark.parametrize("forks", [0, None])
def test_a_reused_process_id_is_never_signalled(
    guest: LocalGuest, forks: int | None
) -> None:
    """After so many other processes, or where nobody counts them."""
    control = guest.start(SLEEP)
    identity = identity_of(control)
    changed = {**identity, "starttime": "1", "child_starttime": "1", "forks": forks}
    (control / "identity").write_text(json.dumps(changed))

    with mock.patch.object(guest_launcher, "_fork_count", return_value=2**22):
        assert guest.close(control) == guest_launcher.UNPROVEN

    assert is_running(pid_of(control))
    assert is_running(pid_of(control, "child"))
    (control / "identity").write_text(json.dumps(identity))
    assert guest.close(control) == 0


def test_processes_of_an_earlier_boot_are_never_looked_for(guest: LocalGuest) -> None:
    control = guest.start(SLEEP)
    identity = identity_of(control)
    (control / "identity").write_text(json.dumps({**identity, "boot_id": "old"}))

    assert guest.state(control) == ProcessState("gone")
    assert guest.close(control) == 0

    assert is_running(pid_of(control))
    (control / "identity").write_text(json.dumps(identity))


def test_an_end_that_takes_too_long_is_not_reported_as_one(guest: LocalGuest) -> None:
    control = guest.start(SLEEP)

    with (
        mock.patch.object(guest_launcher, "KILL_TIMEOUT", 0.05),
        mock.patch.object(guest_launcher, "_signal_group"),
    ):
        assert guest.close(control) == guest_launcher.UNPROVEN

    assert is_running(pid_of(control))


def test_a_close_follows_a_broker_that_removes_its_directory(guest: LocalGuest) -> None:
    control = guest.start(["true"])
    lock = guest_launcher._lock
    removals = []

    def remove_first(directory: str) -> int:
        if not removals:
            removals.append(directory)
            raise FileNotFoundError(directory)
        return lock(directory)

    with mock.patch.object(guest_launcher, "_lock", remove_first):
        assert guest.close(control) == 0

    assert guest.state(control).status in ("closed", "ended")


def test_a_close_needs_no_space(guest: LocalGuest) -> None:
    control = guest.start(SLEEP)
    unknown = guest.control("unknown")
    unknown.mkdir()
    (unknown / "lock").touch()

    with mock.patch("os.open", functools.partial(open_without_space, os.open)):
        assert guest.close(control) == 0
        # Without anything a later start would find, it may still come.
        assert guest.close(unknown) == guest_launcher.UNPROVEN

    assert not is_running(pid_of(control, "child"))
    late = guest.request(ProcessLaunch(["true"], control_path=str(control)))
    assert late == refusal("exists")


def open_without_space(
    open_file: Callable[..., int], path: str, flags: int, *mode: int
) -> int:
    if flags & os.O_CREAT and not Path(path).exists():
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
    return open_file(path, flags, *mode)


async def test_starts_and_closes_at_once_never_leave_a_process(
    guest: LocalGuest,
) -> None:
    for number in range(8):
        control = guest.control(f"race-{number}")
        launch = ProcessLaunch(SLEEP, control_path=str(control))
        starting = asyncio.create_task(start_process(launch))
        await asyncio.sleep(number * 0.012)
        assert await close_process(str(control)) == 0
        await starting

        if (control / "identity").exists():
            assert not guest_launcher._members(identity_of(control)["pgid"])
        # What followed the request to end in time still left its exit code.
        assert (await process_state(str(control))).status in ("closed", "ended")


# --- Status and records ---------------------------------------------------------------


def test_a_directory_without_a_start_is_absent(guest: LocalGuest) -> None:
    assert guest.state(guest.control()) == ProcessState("absent")


def test_a_broken_record_counts_as_none(guest: LocalGuest) -> None:
    control = guest.control()
    control.mkdir()
    (control / "identity").write_text('{"pid"')

    assert guest.state(control) == ProcessState("absent")
    assert guest.close(control) == 0
    (control / "identity").unlink()


def test_a_supervisor_from_before_the_brokers_can_only_be_closed(
    guest: LocalGuest,
) -> None:
    """LEGACY(guest-supervisor): it anchors its group, but serves no socket."""
    control = guest.start(SLEEP)
    identity = identity_of(control)
    for name in ("broker", "child", "child_starttime", "terminal"):
        del identity[name]
    (control / "identity").write_text(json.dumps(identity))

    assert guest.state(control) == ProcessState("lost")
    assert guest.close(control) == 0

    assert not guest_launcher._members(identity["pgid"])


def test_records_of_long_ended_processes_are_removed(guest: LocalGuest) -> None:
    ended, running, fresh = ("0" * 64, "1" * 64, "2" * 64)
    for name in (ended, fresh):
        assert guest.close(guest.control(name)) == 0
    guest.start(SLEEP, name=running)
    (guest.root / "something else").mkdir()
    old = time.time() - guest_launcher.PRUNE_AGE - 1
    for name in (ended, running, "something else"):
        os.utime(guest.root / name, (old, old))

    guest_launcher.prune(str(guest.root))
    assert (guest.root / ended).exists(), "the start pruned a moment ago"
    marker = guest.root / "pruned"
    os.utime(marker, (old, old))
    guest_launcher.prune(str(guest.root))

    assert not (guest.root / ended).exists()
    for name in (running, fresh, "something else"):
        assert (guest.root / name).exists()
    assert guest.state(guest.control(running)) == ProcessState("running")


def test_a_failed_removal_does_not_take_a_start_back(guest: LocalGuest) -> None:
    with mock.patch.object(guest_launcher, "prune", side_effect=OSError(28, "full")):
        control = guest.start(SLEEP)

    assert guest.state(control) == ProcessState("running")


def test_records_of_former_runners_are_removed_too(
    guest: LocalGuest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LEGACY(guest-supervisor): only below the guest's own directory."""
    former = tmp_path / ("0" * 64)
    assert guest.close(former) == 0
    old = time.time() - guest_launcher.PRUNE_AGE - 1
    os.utime(former, (old, old))
    monkeypatch.setattr(guest_launcher, "FORMER_CONTROL_ROOT", str(tmp_path))

    guest.start(SLEEP, name="elsewhere")
    assert former.exists()
    monkeypatch.setattr(guest_launcher, "CONTROL_ROOT", str(guest.root))
    guest.start(SLEEP)

    assert not former.exists()


def test_the_token_is_that_of_this_boot(guest: LocalGuest) -> None:
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    start = Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()[19]

    assert guest.launcher("", "token") == Reply(
        0, {"boot_id": boot_id, "init_starttime": start}
    )


def test_the_token_of_a_windows_guest_changes_with_boots_and_clones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MSYS2 has no boot id; the registry counts boots, the bootstrap seeds."""
    answers = {"BootId": (7).to_bytes(4, "little"), "instance-id": b"seed-1\r\n"}

    def windows_open(path: str, mode: str = "r", **_: object) -> IO[str] | IO[bytes]:
        answer = answers.get(path.rsplit("/", 1)[1])
        if answer is None:
            raise FileNotFoundError(path)
        return io.BytesIO(answer) if "b" in mode else io.StringIO(answer.decode())

    monkeypatch.setattr(guest_launcher, "open", windows_open, raising=False)
    token = {"boot_id": "windows-seed-1-7", "init_starttime": "7"}
    assert guest_launcher.guest_token() == token

    answers["BootId"] = (8).to_bytes(4, "little")
    assert guest_launcher.guest_token() != token


def test_unknown_requests_are_refused(guest: LocalGuest) -> None:
    assert guest.launcher(str(guest.control()), "restart") == Reply(127, {})
