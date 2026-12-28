"""The guest broker with a pseudo terminal instead of pipes."""

from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from src.runtime import guest_broker, guest_channels, guest_launcher
from src.runtime.managed_process import TerminalSize
from tests.support.guest import (
    LocalGuest,
    RawClient,
    is_running,
    kill,
    output_of,
    pid_of,
)
from tests.support.waiting import wait_until

RING = guest_broker.TERMINAL_RING


def test_a_terminal_is_a_terminal(guest: LocalGuest) -> None:
    # The tty of uutils (Ubuntu 26.04) ends its line only if a shell does it.
    command = (
        "echo $(tty); stty size; echo $TERM $SSH_TTY; stty -a | grep -o iutf8; exit 3"
    )
    control = guest.start(
        ["sh", "-c", command], kind="terminal", size=TerminalSize(cols=100, rows=30)
    )

    with RawClient(control) as client:
        client.attach()
        frames = client.receive_until("exit")
        client.send("ack", exit=True, forget=True)
        assert client.ended()

    tty, size, names, modes = output_of(frames).decode().splitlines()
    assert tty.startswith("/dev/pts/")
    assert size == "30 100"
    assert names == f"xterm-256color {tty}"
    assert modes == "iutf8"
    assert frames[-1].header["code"] == 3


def test_a_terminal_of_windows_stays_with_the_process_that_opened_it(
    guest: LocalGuest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """MSYS2 runs native programs in it by threads of that process."""
    opened, open_terminal = tmp_path / "opened", os.openpty
    replace_process = guest_launcher._replace_process

    def openpty() -> tuple[int, int]:
        opened.write_text(str(os.getpid()))
        return open_terminal()

    def run_child(
        program: str, command: list[str], environment: dict[str, str]
    ) -> None:
        assert guest_launcher._LOAD not in command
        replace_process(program, command, environment)

    monkeypatch.setattr(guest_launcher, "WINDOWS", True)
    monkeypatch.setattr(guest_launcher, "import_module", mock.Mock())
    monkeypatch.setattr(os, "openpty", openpty)
    monkeypatch.setattr("tests.support.guest._continue_as", run_child)
    monkeypatch.setenv("NAME", "session")

    child = ["sh", "-c", 'read line; echo "$NAME: $line"; exit 3']
    control = guest.start(child, kind="terminal")

    broker = pid_of(control)
    assert opened.read_text() == str(broker)
    # The process's end of the terminal is that process's alone.
    open_files = [os.readlink(f) for f in Path(f"/proc/{broker}/fd").iterdir()]
    assert not [name for name in open_files if name.startswith("/dev/pts/")]
    with RawClient(control) as client:
        client.attach()
        client.send("write", b"hello\n", seq=1)
        frames = client.receive_until("exit")
        client.send("ack", exit=True, forget=True)
        assert client.ended()
    assert output_of(frames) == b"hello\r\nsession: hello\r\n"
    assert frames[-1].header["code"] == 3


def test_control_characters_reach_the_foreground_process(guest: LocalGuest) -> None:
    control = guest.start(["cat"], kind="terminal")

    with RawClient(control) as client:
        client.attach()
        client.send("write", b"ready\n", seq=1)
        # The terminal's echo, then the program's own: now it surely runs.
        client.receive_text(b"ready\r\nready\r\n")
        client.send("write", b"\x03", seq=2)
        assert client.receive_until("exit")[-1].header["code"] == 128 + signal.SIGINT


def test_a_terminal_can_be_resized(guest: LocalGuest) -> None:
    script = "trap 'stty size' WINCH; echo ready; while :; do sleep 0.01; done"
    control = guest.start(["sh", "-c", script], kind="terminal")

    with RawClient(control) as client:
        client.attach()
        client.receive_text(b"ready\r\n")
        client.send("resize", cols=132, rows=50)
        assert client.receive_text(b"\r\n") == b"50 132\r\n"


@pytest.mark.parametrize(
    "size", [{}, {"cols": 0, "rows": 1}, {"cols": 1, "rows": 65536}, {"cols": "1"}]
)
def test_sizes_no_terminal_has_are_refused(
    guest: LocalGuest, size: dict[str, Any]
) -> None:
    control = guest.start(["cat"], kind="terminal")

    with RawClient(control) as client:
        client.attach()
        client.send("resize", **size)
        assert client.receive().header == {"op": "error", "code": "resize"}


def test_pipes_have_no_size(guest: LocalGuest) -> None:
    control = guest.start(["cat"])

    with RawClient(control) as client:
        client.attach()
        client.send("resize", cols=80, rows=24)
        assert client.receive().header == {"op": "error", "code": "resize"}


def test_a_client_that_comes_back_gets_the_last_output_again(
    guest: LocalGuest,
) -> None:
    control = guest.start(["sh", "-c", "stty -echo; echo hello; cat"], kind="terminal")
    with RawClient(control) as client:
        client.attach()
        shown = client.receive_text(b"hello\r\n")
        # Confirming output of a terminal does not make it unavailable.
        client.send("ack", stdout=len(shown))
        client.send("write", b"more\n", seq=1)
        client.receive_text(b"more\r\n")

    with RawClient(control) as client:
        attached = client.attach()
        assert (attached.header["stdout"], attached.header["seq"]) == (0, 1)
        assert output_of([client.receive()]) == b"hello\r\nmore\r\n"
        assert client.attach(stdout=7).header["stdout"] == 7
        assert output_of([client.receive()]) == b"more\r\n"


def test_nobody_watching_never_stops_a_terminal(guest: LocalGuest) -> None:
    count = 4 * RING
    script = f"import os; [os.write(1, b'%09d\\n' % n) for n in range({count // 10})]"
    control = guest.start([sys.executable, "-I", "-S", "-c", script], kind="terminal")
    assert wait_until((control / "exit").exists)

    with RawClient(control) as client:
        attached = client.attach().header
        output = output_of(client.receive_until("exit"))

    lines = count // 10
    assert attached["stdout"] == lines * 11 - RING
    assert len(output) == RING
    assert output.endswith(b"%09d\r\n" % (lines - 1))


def test_a_terminal_waits_for_a_client_that_makes_progress(guest: LocalGuest) -> None:
    lines = 3 * RING // 11
    script = f"import os; [os.write(1, b'%09d\\n' % n) for n in range({lines})]"
    control = guest.start([sys.executable, "-I", "-S", "-c", script], kind="terminal")

    received, pause = 0, threading.Event()
    with RawClient(control) as client:
        client.attach()
        while (frame := client.receive()).header["op"] != "exit":
            assert received in (0, frame.header["position"])
            position = frame.header["position"]
            assert isinstance(position, int)
            received = position + len(frame.payload)
            pause.wait(0.002)

    assert received == lines * 11


def test_a_client_that_takes_nothing_stops_a_terminal_only_for_a_while(
    guest: LocalGuest,
) -> None:
    script = f"import os; [os.write(1, bytes(1024)) for _ in range({8 * RING // 1024})]"
    with mock.patch.object(guest_channels, "STALLED", 2):
        control = guest.start(
            [sys.executable, "-I", "-S", "-c", script], kind="terminal"
        )

    with RawClient(control) as client:
        client.attach()
        assert not wait_until((control / "exit").exists, timeout=0.3)
        assert wait_until((control / "exit").exists)


def test_closing_a_terminal_hangs_it_up(guest: LocalGuest) -> None:
    script = "trap 'echo hung up; exit 4' HUP; echo ready; while :; do sleep 0.01; done"
    control = guest.start(["sh", "-c", script], kind="terminal")

    with RawClient(control) as client:
        client.attach()
        client.receive_until("output")
        client.send("terminate", forget=True)
        frames = client.receive_until("terminated") + client.receive_until("exit")
        assert client.ended()

    assert output_of(frames).endswith(b"hung up\r\n")
    assert frames[-1].header["code"] == 4
    assert wait_until(lambda: not control.exists())


def test_a_terminal_that_ignores_the_hangup_is_killed(guest: LocalGuest) -> None:
    with mock.patch.object(guest_broker, "HANGUP_GRACE", 0.2):
        control = guest.start(
            ["sh", "-c", "trap '' HUP; echo ready; sleep 60; sleep 60"],
            kind="terminal",
        )
    shell = pid_of(control, "child")

    with RawClient(control) as client:
        client.attach()
        client.receive_until("output")
        client.send("terminate")
        client.receive_until("terminated")

    assert not is_running(shell)


def test_jobs_of_a_terminal_may_outlive_it(guest: LocalGuest) -> None:
    command = "(trap '' HUP; exec sleep 60) >/dev/null 2>&1 & echo $!; sleep 0.1"
    control = guest.start(["sh", "-c", command], kind="terminal")

    with RawClient(control) as client:
        client.attach()
        frames = client.receive_until("exit")

    job = int(output_of(frames))
    assert is_running(job)
    kill(job)


def test_the_last_words_of_a_terminal_wait_for_a_slow_client(
    guest: LocalGuest, tmp_path: Path
) -> None:
    """The process ended while its output is still in the kernel's hands."""
    attached = tmp_path / "attached"
    # Before that, a terminal keeps only the latest output.
    script = f"""if True:
        import os, time
        while not os.path.exists({str(attached)!r}):
            time.sleep(0.01)
        os.write(1, bytes({2 * RING}) + b"end")
    """
    control = guest.start([sys.executable, "-I", "-S", "-c", script], kind="terminal")

    with RawClient(control) as client:
        client.attach()
        attached.touch()
        threading.Event().wait(0.2)
        output = output_of(client.receive_until("exit"))

    assert output == bytes(2 * RING) + b"end"
    assert not os.path.exists(f"/proc/{pid_of(control, 'child')}/cwd")
