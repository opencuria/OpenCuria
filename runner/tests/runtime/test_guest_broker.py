"""The guest broker: real processes, driven over its socket byte by byte."""

from __future__ import annotations

import hashlib
import os
import signal
import sys
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from src.runtime import guest_broker, guest_channels
from src.runtime.managed_process import ProcessState
from tests.support.guest import (
    Frame,
    LocalGuest,
    RawClient,
    is_running,
    output_of,
    pid_of,
)
from tests.support.waiting import wait_until

MIB = 1024 * 1024


def python(code: str) -> list[str]:
    """Return a command that runs Python code."""
    return [sys.executable, "-I", "-S", "-c", code]


def numbers(count: int) -> bytes:
    """Return the output of ``seq 1 <count>``."""
    return b"".join(b"%d\n" % number for number in range(1, count + 1))


# --- Output ---------------------------------------------------------------------------


def test_output_waits_for_the_first_client_and_the_exit_code_follows_it(
    guest: LocalGuest,
) -> None:
    control = guest.start(["sh", "-c", "echo out; echo err >&2; exit 7"])
    assert wait_until((control / "exit").exists)

    with RawClient(control) as client:
        attached = client.attach().header
        frames = client.receive_until("exit")

    assert attached == {
        "op": "attached",
        "stdout": 0,
        "stderr": 0,
        "seq": 0,
        "exit": 7,
    }
    assert output_of(frames) == b"out\n"
    assert output_of(frames, "stderr") == b"err\n"
    assert frames[-1] == Frame({"op": "exit", "code": 7}, b"")
    assert guest.state(control) == ProcessState("ended", 7, 4, 4)


def test_a_connection_that_breaks_in_the_middle_loses_and_repeats_nothing(
    guest: LocalGuest,
) -> None:
    expected = numbers(200_000)
    control = guest.start(["seq", "1", "200000"])
    received = b""
    last: Frame | None = None

    while last is None:
        with RawClient(control) as client:
            client.attach(stdout=len(received))
            for _ in range(3):
                frame = client.receive()
                received += output_of([frame])
                client.send("ack", stdout=len(received) // 2, stderr=0)
                if frame.header["op"] == "exit":
                    last = frame
                    break
            # Whatever was on its way is lost with the connection.

    assert last.header["code"] == 0
    assert len(received) == len(expected)
    assert hashlib.sha256(received).digest() == hashlib.sha256(expected).digest()


def test_confirmed_output_is_forgotten_and_the_rest_offered_again(
    guest: LocalGuest,
) -> None:
    control = guest.start(["sh", "-c", "printf 0123456789; read -r _"])
    with RawClient(control) as client:
        client.attach()
        assert output_of(client.receive_until("output")) == b"0123456789"
        client.send("ack", stdout=4)

    with RawClient(control) as client:
        assert client.attach().header["stdout"] == 4
        assert output_of([client.receive()]) == b"456789"
        # Never before the oldest byte there is, never after the newest.
        assert client.attach(stdout=2).header["stdout"] == 4
        assert output_of([client.receive()]) == b"456789"
        assert client.attach(stdout=99).header["stdout"] == 10


def test_a_process_waits_while_too_much_output_is_unconfirmed(
    guest: LocalGuest,
) -> None:
    size, limit = 3 * MIB, 256 * 1024
    code = f"import os; [os.write(1, b'x' * 65536) for _ in range({size // 65536})]"
    control = guest.start(
        ["sh", "-c", 'echo first >&2; "$@"; echo last >&2', "sh", *python(code)],
        output_limit=limit,
    )

    with RawClient(control) as client:
        client.attach()
        assert wait_until(lambda: _held(client) >= limit)
        held = _held(client)
        assert held <= limit + guest_channels.CHUNK
        assert not wait_until(lambda: _held(client) != held, timeout=0.2)
        assert not (control / "exit").exists()

    received: dict[str, Any] = {"stdout": 0, "stderr": 0}
    with RawClient(control) as client:
        client.attach()
        while (frame := client.receive()).header["op"] != "exit":
            received[str(frame.header["stream"])] += len(frame.payload)
            client.send("ack", **received)

    assert received == {"stdout": size, "stderr": len(b"first\nlast\n")}


def test_a_client_that_reads_late_gets_everything(guest: LocalGuest) -> None:
    control = guest.start(python(f"import os; os.write(1, bytes({MIB}))"))
    assert wait_until((control / "exit").exists)

    with RawClient(control) as client:
        client.attach()
        # The connection fills up; from then on only its reader matters.
        assert not wait_until(lambda: not is_running(pid_of(control)), timeout=0.2)
        frames = client.receive_until("exit")

    assert output_of(frames) == bytes(MIB)


def _held(client: RawClient) -> int:
    """Return how much output the broker holds."""
    client.send("status")
    header = client.receive_until("status")[-1].header
    names = ("stdout", "stderr", "stdout_start", "stderr_start")
    values = [header[name] for name in names]
    stdout, stderr, stdout_start, stderr_start = map(int, map(str, values))
    return stdout - stdout_start + stderr - stderr_start


def test_a_full_stream_does_not_hold_up_the_other_one(guest: LocalGuest) -> None:
    limit = 128 * 1024
    code = f"import os; os.write(1, b'x' * {4 * limit})"
    control = guest.start(
        ["sh", "-c", '"$@" & sleep 0.3; echo error >&2; wait', "sh", *python(code)],
        output_limit=limit,
    )

    with RawClient(control) as client:
        client.attach()
        frames = [client.receive()]
        while not output_of(frames, "stderr"):
            frames.append(client.receive())

    assert output_of(frames, "stderr") == b"error\n"
    assert not (control / "exit").exists()


# --- Input ----------------------------------------------------------------------------


def test_input_is_applied_once_and_in_order(guest: LocalGuest) -> None:
    control = guest.start(["cat"])
    with RawClient(control) as client:
        client.attach()
        client.send("write", b"one ", seq=1)
        client.send("write", b"one ", seq=1)
        client.send("write", b"three", seq=3)
        refused = client.receive_until("error")[-1]
        client.send("write", b"two ", seq=2)
        # What is not confirmed yet may be lost with the connection.
        confirmed = client.receive_until("written")[-1]

    # The next client repeats what it does not know to be accepted.
    with RawClient(control) as client:
        assert client.attach(stdout=0).header["seq"] == 2
        client.send("write", b"two ", seq=2)
        client.send("write", b"three", seq=3)
        client.send("eof", seq=4)
        client.send("eof", seq=4)
        client.send("write", b"late", seq=5)
        frames = client.receive_until("exit")

    assert refused.header == {"op": "error", "code": "gap", "seq": 3}
    assert confirmed.header["seq"] == 2
    assert output_of(frames) == b"one two three"
    assert frames[-1].header["code"] == 0


def test_input_beyond_the_limit_is_refused_until_the_process_reads(
    guest: LocalGuest,
) -> None:
    piece, go = b"x" * MIB, guest.root / "go"
    os.mkfifo(go)
    with mock.patch.object(guest_channels, "INPUT_LIMIT", MIB):
        control = guest.start(["sh", "-c", f"read -r _ < {go}; cat | wc -c"])

    with RawClient(control) as client:
        client.attach()
        client.send("write", piece, seq=1)
        accepted = client.receive_until("written")[-1].header
        client.send("write", piece, seq=2)
        refused = client.receive_until("error")[-1].header
        go.write_text("go\n")
        drained = client.receive_until("written")[-1].header
        client.send("write", piece, seq=2)
        client.send("eof", seq=3)
        frames = client.receive_until("exit")

    assert accepted["seq"] == 1
    assert int(str(accepted["queued"])) > 0
    assert refused == {"op": "error", "code": "full", "seq": 2}
    assert drained == {"op": "written", "seq": 1, "queued": 0, "closed": False}
    assert output_of(frames).strip() == b"%d" % (2 * MIB)


def test_a_process_that_closes_its_input_is_reported_and_runs_on(
    guest: LocalGuest,
) -> None:
    control = guest.start(["sh", "-c", "exec <&-; echo closed; sleep 0.3; echo end"])

    with RawClient(control) as client:
        client.attach()
        assert output_of(client.receive_until("output")) == b"closed\n"
        client.send("write", b"nobody reads this", seq=1)
        written = client.receive_until("written")[-1].header
        frames = client.receive_until("exit")

    assert written == {"op": "written", "seq": 1, "queued": 0, "closed": True}
    assert output_of(frames) == b"end\n"
    assert frames[-1].header["code"] == 0


# --- Clients --------------------------------------------------------------------------


def test_the_broker_says_hello_with_its_version(guest: LocalGuest) -> None:
    control = guest.start(["cat"])

    with RawClient(control) as client:
        client.send("hello", v=1, new_key=None)
        assert client.receive().header == {
            "op": "hello",
            "v": guest_broker.VERSION,
            "pid": pid_of(control),
        }


def test_a_new_client_replaces_the_attached_one(guest: LocalGuest) -> None:
    control = guest.start(["cat"])

    with RawClient(control) as old, RawClient(control) as new:
        old.attach()
        old.send("write", b"a", seq=1)
        old.receive_until("output")
        assert new.attach().header["seq"] == 1
        assert old.receive_until("error")[-1].header["code"] == "replaced"
        assert old.ended()
        assert output_of([new.receive()]) == b"a"
        new.send("write", b"b", seq=2)
        assert output_of(new.receive_until("output")[-1:]) == b"b"


@pytest.mark.parametrize(
    "request_",
    [
        {"operation": "write", "payload": b"x", "seq": 1},
        {"operation": "eof", "seq": 1},
        {"operation": "ack", "stdout": 1},
        {"operation": "resize", "cols": 1, "rows": 1},
    ],
)
def test_only_the_attached_client_may_drive_the_process(
    guest: LocalGuest, request_: dict[str, Any]
) -> None:
    control = guest.start(["cat"])

    with RawClient(control) as client:
        client.send(**request_)
        assert client.receive().header == {"op": "error", "code": "detached"}
        assert client.attach().header["seq"] == 0


def test_unknown_operations_are_refused_and_change_nothing(guest: LocalGuest) -> None:
    control = guest.start(["cat"])

    with RawClient(control) as client:
        client.send("teleport", b"payload", to="moon")
        assert client.receive().header == {"op": "error", "code": "operation"}
        assert client.attach().header["seq"] == 0


@pytest.mark.parametrize(
    "data",
    [
        (2).to_bytes(4, "big") + bytes(4) + b"[]",
        (guest_channels.MAX_HEADER + 1).to_bytes(4, "big") + bytes(4),
        (2).to_bytes(4, "big") + (guest_channels.MAX_PAYLOAD + 1).to_bytes(4, "big"),
        (14).to_bytes(4, "big") + bytes(4) + b'{"op":"write"}',
    ],
    ids=["no object", "long header", "long payload", "input without a number"],
)
def test_a_client_that_breaks_the_protocol_is_disconnected(
    guest: LocalGuest, data: bytes
) -> None:
    control = guest.start(["cat"])

    with RawClient(control) as client:
        client.attach()
        client.socket.sendall(data)
        assert client.receive().header == {"op": "error", "code": "frame"}
        assert client.ended()
    with RawClient(control) as client:
        client.attach()
        client.send("write", b"still here", seq=1)
        assert output_of(client.receive_until("output")[-1:]) == b"still here"


def test_the_number_of_connections_is_bounded(guest: LocalGuest) -> None:
    control = guest.start(["cat"])

    clients = [RawClient(control) for _ in range(guest_broker.MAX_CLIENTS)]
    for client in clients:
        client.send("status")
        assert client.receive().header["attached"] is False
    with RawClient(control) as refused:
        assert refused.ended()
    clients.pop().socket.close()

    def connects() -> bool:
        with RawClient(control) as client:
            client.send("status")
            try:
                return client.receive().header["op"] == "status"
            except (EOFError, ConnectionResetError):
                return False

    assert wait_until(connects)
    for client in clients:
        client.socket.close()


def test_status_tells_what_the_broker_holds(guest: LocalGuest) -> None:
    control = guest.start(["sh", "-c", "read -r line; echo $line; echo e >&2; cat"])
    with RawClient(control) as client:
        client.attach()
        client.send("write", b"hello\n", seq=1)
        frames = client.receive_until("output")
        while not output_of(frames, "stderr") or not output_of(frames):
            frames.append(client.receive())
        client.send("ack", stdout=2, stderr=0)
        client.send("status")
        assert client.receive_until("status")[-1].header == {
            "op": "status",
            "stdout": 6,
            "stdout_start": 2,
            "stderr": 2,
            "stderr_start": 0,
            "seq": 1,
            "queued": 0,
            "attached": True,
            "exit": None,
        }


# --- End of a process -----------------------------------------------------------------


def test_a_signal_that_ends_the_process_is_its_exit_code(guest: LocalGuest) -> None:
    control = guest.start(["sh", "-c", "kill -SEGV $$"])

    with RawClient(control) as client:
        client.attach()
        assert client.receive_until("exit")[-1].header["code"] == 128 + signal.SIGSEGV


def test_a_stream_ends_with_the_last_process_of_its_group(guest: LocalGuest) -> None:
    control = guest.start(["sh", "-c", "(sleep 0.4; echo late) & echo early"])

    with RawClient(control) as client:
        client.attach()
        frames = client.receive_until("exit")

    assert output_of(frames) == b"early\nlate\n"


def test_a_command_ends_with_its_main_process(guest: LocalGuest) -> None:
    command = "sleep 60 </dev/null & echo $!; exit 3"
    control = guest.start(["sh", "-c", command], kind="command")

    with RawClient(control) as client:
        client.attach()
        frames = client.receive_until("exit")
        client.send("ack", exit=True)
        assert client.ended()

    left_behind = int(output_of(frames))
    assert frames[-1].header["code"] == 3
    assert is_running(left_behind)
    # A close after the end leaves what the command started on purpose.
    assert guest.close(control) == 0
    assert is_running(left_behind)
    os.kill(left_behind, signal.SIGKILL)


def test_a_command_that_leaves_an_endless_writer_still_ends(guest: LocalGuest) -> None:
    command = "yes & echo $! >&2; sleep 0.1"
    control = guest.start(["sh", "-c", command], kind="command", output_limit=MIB)

    received = 0
    with RawClient(control) as client:
        client.attach()
        frames = [client.receive()]
        while frames[-1].header["op"] != "exit":
            received += len(frames[-1].payload)
            frames.append(client.receive())
        client.send("ack", exit=True)
        assert client.ended()

    writer = int(output_of(frames, "stderr"))
    assert received <= MIB + 2 * guest_channels.PIPE_CAPACITY
    # Its next output finds nobody.
    assert wait_until(lambda: not is_running(writer))


def test_the_last_output_is_delivered_beyond_the_limit(guest: LocalGuest) -> None:
    limit = 64 * 1024
    data = b"x" * limit
    control = guest.start(
        python(f"import os; os.write(1, b'x' * {limit}); os.write(1, b'end')"),
        output_limit=limit,
    )
    assert wait_until((control / "exit").exists)

    with RawClient(control) as client:
        client.attach()
        assert output_of(client.receive_until("exit")) == data + b"end"


def test_a_confirmed_result_ends_the_broker_and_stays_recorded(
    guest: LocalGuest,
) -> None:
    control = guest.start(["true"])
    broker = pid_of(control)

    with RawClient(control) as client:
        client.attach()
        client.receive_until("exit")
        assert is_running(broker)
        client.send("ack", exit=True)
        assert client.ended()

    assert wait_until(lambda: not is_running(broker))
    assert sorted(path.name for path in control.iterdir()) == [
        "exit",
        "identity",
        "lock",
    ]
    assert guest.state(control) == ProcessState("ended", 0, 0, 0)


def test_a_result_can_be_dropped_with_every_record(guest: LocalGuest) -> None:
    control = guest.start(["true"])

    with RawClient(control) as client:
        client.attach()
        client.receive_until("exit")
        client.send("ack", forget=True)
        assert client.ended()

    assert wait_until(lambda: not control.exists())


def test_an_ended_process_waits_only_so_long_for_a_client(guest: LocalGuest) -> None:
    with mock.patch.object(guest_broker, "LINGER", 0.3):
        control = guest.start(["sh", "-c", "exit 4"])
    broker = pid_of(control)
    with RawClient(control) as client:
        # While somebody is attached it waits for the confirmation.
        client.attach()
        client.receive_until("exit")
        assert not wait_until(lambda: not is_running(broker), timeout=0.5)

    assert wait_until(lambda: not is_running(broker))
    assert not (control / "socket").exists()
    assert guest.state(control).code == 4


def test_a_process_nobody_comes_back_to_is_ended(
    guest: LocalGuest, tmp_path: Path
) -> None:
    """A runner that lost its records, or is gone for good, never ends it."""
    helper = tmp_path / "helper"
    script = f"trap '' TERM; sleep 600 & echo $! > {helper}; wait"
    with mock.patch.object(guest_broker, "UNATTENDED", 2):
        control = guest.start(["sh", "-c", script])
    broker = pid_of(control)
    with RawClient(control) as client:
        client.attach()
        # While somebody is attached it runs for as long as it wants.
        assert not wait_until((control / "exit").exists, timeout=2.5)

    assert wait_until((control / "exit").exists)
    assert not is_running(int(helper.read_text()))
    # What became of it is there for whoever comes after all.
    assert is_running(broker)
    with RawClient(control) as client:
        client.attach()
        assert client.receive_until("exit")[-1].header["code"] == 128 + signal.SIGKILL


@pytest.mark.parametrize("before_the_end", [False, True])
def test_a_guest_that_shuts_down_never_waits_for_a_client(
    guest: LocalGuest, *, before_the_end: bool
) -> None:
    """Its init asks everybody with TERM and waits 90 seconds for the last."""
    control = guest.start(["sh", "-c", "read x; exit 4"])
    broker = pid_of(control)
    if before_the_end:
        os.kill(broker, signal.SIGTERM)
    with RawClient(control) as client:
        client.attach()
        # The broker never leaves its process alone.
        assert not wait_until(lambda: not is_running(broker), timeout=0.2)
        client.send("eof", seq=1)
        client.receive_until("exit")
    if not before_the_end:
        assert not wait_until(lambda: not is_running(broker), timeout=0.2)
        os.kill(broker, signal.SIGTERM)

    assert wait_until(lambda: not is_running(broker))
    assert guest.state(control).code == 4


def test_a_full_disk_does_not_lose_the_result_of_an_attached_client(
    guest: LocalGuest,
) -> None:
    with mock.patch.object(guest_broker, "_write_file", _write_only("identity")):
        control = guest.start(["sh", "-c", "echo out; exit 5"])

    with RawClient(control) as client:
        client.attach()
        frames = client.receive_until("exit")

    assert output_of(frames) == b"out\n"
    assert frames[-1].header["code"] == 5
    assert not (control / "exit").exists()


_write_file = guest_broker._write_file


def _write_only(*names: str):
    """Return ``_write_file`` on a disk that has room for these files only."""
    return lambda name, text: name in names and _write_file(name, text)


def test_files_of_a_full_disk_are_reported(tmp_path: Path) -> None:
    assert not _write_file(str(tmp_path / "missing" / "exit"), "{}")
    assert _write_file(str(tmp_path / "exit"), "{}")
    assert [path.name for path in tmp_path.iterdir()] == ["exit"]
