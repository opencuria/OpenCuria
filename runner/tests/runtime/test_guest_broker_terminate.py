"""The guest broker: how it ends a process, and starts it refuses."""

from __future__ import annotations

import os
import signal
import time
from unittest import mock

import pytest

from src.runtime import guest_broker, guest_launcher
from src.runtime.managed_process import ProcessLaunch, ProcessState
from tests.support.guest import (
    LocalGuest,
    RawClient,
    is_running,
    output_of,
    pid_of,
    refusal,
)
from tests.support.waiting import wait_until

#: Ignores TERM and has a child that does so too; prints that child's pid.
STUBBORN = "trap '' TERM; sleep 60 & echo $!; wait; wait"


def test_a_process_gets_the_chance_to_end_by_itself(guest: LocalGuest) -> None:
    command = "trap 'echo bye; exit 9' TERM; echo ready; while :; do sleep 0.01; done"
    control = guest.start(["sh", "-c", command])

    with RawClient(control) as client:
        client.attach()
        client.receive_until("output")
        client.send("terminate")
        frames = client.receive_until("terminated")
        frames += client.receive_until("exit")
        assert client.ended()

    assert output_of(frames) == b"bye\n"
    assert frames[-1].header["code"] == 9


def test_what_ignores_the_request_is_killed_with_its_whole_group(
    guest: LocalGuest,
) -> None:
    control = guest.start(["sh", "-c", STUBBORN])
    broker = pid_of(control)
    with RawClient(control) as watching, RawClient(control) as closing:
        watching.attach()
        child = int(watching.receive_text(b"\n"))
        started = time.monotonic()
        # Whoever asks need not be attached; asking twice changes nothing.
        closing.send("terminate")
        closing.send("terminate")
        assert closing.receive().header == {"op": "terminated"}
        assert time.monotonic() - started >= guest_broker.TERM_GRACE
        frames = watching.receive_until("exit")

    assert frames[-1].header["code"] == 128 + signal.SIGKILL
    assert not is_running(child)
    assert wait_until(lambda: not is_running(broker))
    assert (control / "closed").exists()
    assert not (control / "socket").exists()


def test_a_member_that_joins_the_group_late_is_killed_too(guest: LocalGuest) -> None:
    # Forks all the time, so a single look at the group cannot find everybody.
    command = "trap '' TERM; while :; do sleep 0.05 & done"
    with mock.patch.object(guest_broker, "TERM_GRACE", 0.05):
        control = guest.start(["sh", "-c", command])
    group = pid_of(control)

    with RawClient(control) as client:
        client.send("terminate")
        client.receive_until("terminated")

    assert wait_until(lambda: not guest_launcher._members(group))


def test_nothing_starts_after_the_end(guest: LocalGuest) -> None:
    control = guest.start(["cat"])
    with RawClient(control) as client:
        client.send("terminate")
        client.receive_until("terminated")
        assert client.ended()

    again = guest.request(ProcessLaunch(["cat"], control_path=str(control)))

    assert again == refusal("closed")
    assert guest.close(control) == 0


def test_an_ended_process_only_has_its_broker_ended(guest: LocalGuest) -> None:
    command = "sleep 60 </dev/null >/dev/null 2>&1 & echo $!"
    control = guest.start(["sh", "-c", command], kind="command")
    with RawClient(control) as client:
        client.attach()
        left_behind = int(output_of(client.receive_until("exit")))
        client.send("terminate", forget=True)
        client.receive_until("terminated")
        assert client.ended()

    assert is_running(left_behind)
    os.kill(left_behind, signal.SIGKILL)
    assert wait_until(lambda: not control.exists())


def test_signals_for_its_group_do_not_end_the_broker(guest: LocalGuest) -> None:
    control = guest.start(["sh", "-c", "trap '' TERM HUP INT; echo ready; cat"])
    broker = pid_of(control)
    with RawClient(control) as client:
        client.attach()
        client.receive_until("output")
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            os.killpg(broker, number)
        client.send("write", b"alive", seq=1)
        assert output_of(client.receive_until("output")[-1:]) == b"alive"


@pytest.mark.parametrize(
    ("record", "code"), [("closed", "closed"), ("identity", "exists")]
)
def test_a_start_that_lost_the_race_for_the_directory_runs_nothing(
    guest: LocalGuest, record: str, code: str
) -> None:
    """The launcher looked before the other one got the lock; the broker after."""
    marker = guest.root / "ran"
    control = guest.control()
    prepare = guest_launcher._Launch.prepare

    def prepare_and_lose(launch: guest_launcher._Launch) -> None:
        prepare(launch)
        (control / record).write_text("{}")

    with mock.patch.object(guest_launcher._Launch, "prepare", prepare_and_lose):
        reply = guest.request(
            ProcessLaunch(["touch", str(marker)], control_path=str(control))
        )

    assert reply == refusal(code)
    assert not marker.exists()
    assert not (control / "socket").exists()
    (control / record).unlink()


def test_nothing_runs_that_a_close_could_not_find(guest: LocalGuest) -> None:
    """Without a recorded identity, for instance on a full disk, a start fails."""
    marker = guest.root / "ran"
    control = guest.control()

    with mock.patch.object(guest_broker, "_write_file", return_value=False):
        reply = guest.request(
            ProcessLaunch(["touch", str(marker)], control_path=str(control))
        )

    assert reply == refusal("spawn", "disk")
    assert not marker.exists()
    assert guest.state(control) == ProcessState("closed")


def test_a_broker_that_dies_during_the_start_never_lets_the_process_run(
    guest: LocalGuest,
) -> None:
    marker = guest.root / "ran"
    control = guest.control()

    def die(broker: guest_broker.Broker) -> None:
        del broker
        os.kill(os.getpid(), signal.SIGKILL)

    with mock.patch.object(guest_broker.Broker, "open", die):
        reply = guest.request(
            ProcessLaunch(["touch", str(marker)], control_path=str(control))
        )

    assert reply == refusal("spawn", "the broker ended")
    assert not wait_until(marker.exists, timeout=0.1)


def test_a_termination_of_an_ended_process_has_nothing_to_wait_for() -> None:
    """A terminal ends before a slow client has its output; nothing may spin."""
    process = guest_broker._Process(os.getpid(), whole_group=False, terminal=True)
    process.code = 0
    process.advance(1.0)

    process.terminate(2.0)

    assert process.ended
    assert process.next_look() is None


def test_a_start_replaces_the_socket_a_crashed_guest_left(guest: LocalGuest) -> None:
    control = guest.control()
    control.mkdir()
    (control / "socket").write_text("")
    guest.start(["cat"])

    with RawClient(control) as client:
        assert client.attach().header["op"] == "attached"


def test_an_isolated_home_goes_with_its_process(guest: LocalGuest) -> None:
    home = guest.root / "home"
    home.mkdir()
    (home / "file").write_text("private")
    become_broker = guest_launcher._become_broker

    def with_home(launch: guest_launcher._Launch, *arguments) -> None:
        launch.home = str(home)
        become_broker(launch, *arguments)

    with mock.patch.object(guest_launcher, "_become_broker", with_home):
        control = guest.start(["true"])

    assert wait_until((control / "exit").exists)
    assert wait_until(lambda: not home.exists())
