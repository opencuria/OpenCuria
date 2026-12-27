"""Terminals across restarts of the runner, with real brokers in the guest."""

from __future__ import annotations

import asyncio
import base64
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from src.runtime.guest_paths import guest_control_path
from src.services.sessions.terminals import session
from src.services.sessions.terminals.manager import TerminalManager
from src.services.sessions.terminals.store import TerminalStore
from tests.support.guest import is_running, kill, pid_of
from tests.support.restarts import WORKSPACE, Runner
from tests.support.waiting import eventually

#: Numbers the lines it reads: only one that lives on counts on.
PROGRAM = """stty -echo -onlcr; n=0; echo ready
while read -r line; do n=$((n+1)); echo "$n $line"; done"""


@pytest.fixture(autouse=True)
def program() -> Iterator[None]:
    """Let every terminal run the numbering program."""
    with (
        patch.object(TerminalManager, "_shell", lambda _: ["bash", "-c", PROGRAM]),
        patch.object(session, "_FIRST_RETRY", 0.01),
    ):
        yield


async def _start(runner: Runner, owner: str | None = "alice") -> str:
    """Open a terminal and return its id."""
    ask: dict[str, Any] = {"task_id": str(uuid.uuid4())}
    if owner is not None:
        ask["owner"] = owner
    await runner.ask("task:start_terminal", **ask)
    started = runner.backend.of("terminal:started")[-1]
    assert started["position"] == 0
    return started["terminal_id"]


async def _attach(runner: Runner, terminal_id: str, **ask: object) -> Any:
    return await runner.ask(
        "terminal:attach", **{"terminal_id": terminal_id, "owner": "alice", **ask}
    )


async def _type(runner: Runner, terminal_id: str, text: str) -> None:
    data = base64.b64encode(text.encode()).decode()
    await runner.ask("terminal:input", terminal_id=terminal_id, data=data)


def _shown(runner: Runner, terminal_id: str) -> bytes:
    """Return the output as a client puts it together; a gap fails the test."""
    output = b""
    for event in runner.backend.of("terminal:output"):
        if event["terminal_id"] == terminal_id:
            assert event["position"] <= len(output), "output is missing"
            known = len(output) - event["position"]
            output += base64.b64decode(event["data"])[known:]
    return output


def _store(runner: Runner) -> TerminalStore:
    store = runner.service.terminal_manager.store
    assert store is not None
    return store


async def _until(runner: Runner, terminal_id: str, output: bytes) -> None:
    await eventually(lambda: _shown(runner, terminal_id) == output, timeout=10)


@pytest.mark.parametrize("how", ["stop", "kill"])
async def test_a_terminal_goes_on_with_the_next_process(
    runner: Runner, how: str
) -> None:
    terminal_id = await _start(runner)
    await _type(runner, terminal_id, "one\n")
    await _until(runner, terminal_id, b"ready\n1 one\n")

    await runner.restart(getattr(runner, how))
    # Input may come before the runner is attached again.
    await _type(runner, terminal_id, "two\n")
    await _until(runner, terminal_id, b"ready\n1 one\n2 two\n")
    await runner.restart(getattr(runner, how))

    assert await _attach(runner, terminal_id, position=6) == {
        "ok": True,
        "position": 0,
    }, "the next process has to send everything again first"
    await _type(runner, terminal_id, "three\n")
    await _until(runner, terminal_id, b"ready\n1 one\n2 two\n3 three\n")
    assert runner.backend.of("terminal:closed") == []


async def test_only_the_owner_attaches_also_after_a_restart(runner: Runner) -> None:
    owned = await _start(runner)
    nobodys = await _start(runner, owner=None)
    await runner.restart(runner.kill)

    assert (await _attach(runner, owned))["ok"]
    for terminal_id, owner in ((owned, "mallory"), (nobodys, "alice"), ("no", "alice")):
        refused = await _attach(runner, terminal_id, owner=owner)
        assert (refused["ok"], refused["code"]) == (False, "unknown")


async def test_what_a_lost_connection_swallowed_is_sent_again(runner: Runner) -> None:
    terminal_id = await _start(runner)
    await _until(runner, terminal_id, b"ready\n")
    # The connection is gone before anybody notices.
    runner.backend.away = True
    await _type(runner, terminal_id, "unseen\n")
    manager = runner.service.terminal_manager
    await eventually(lambda: manager._terminals[terminal_id]._seen == 15)
    assert _shown(runner, terminal_id) == b"ready\n"
    await runner.disconnect()

    await runner.connect()

    await _until(runner, terminal_id, b"ready\n1 unseen\n")


async def test_connections_that_come_and_go_leave_no_gap(runner: Runner) -> None:
    pause = "[ $((n % 20)) = 0 ] && sleep .01"
    shell = f"stty -onlcr; for n in {{1..4000}}; do echo $n; {pause}; done"
    with patch.object(TerminalManager, "_shell", lambda _: ["bash", "-c", shell]):
        terminal_id = await _start(runner)
    for _ in range(8):
        known = len(_shown(runner, terminal_id))
        await eventually(lambda n=known: len(_shown(runner, terminal_id)) > n)
        await runner.disconnect()
        await asyncio.sleep(0.05)
        await runner.connect()

    await eventually(lambda: bool(runner.backend.of("terminal:closed")), timeout=20)
    expected = b"".join(b"%d\n" % number for number in range(1, 4001))
    assert _shown(runner, terminal_id) == expected


@pytest.mark.parametrize("how", [None, "stop", "kill"])
async def test_the_last_output_waits_for_the_backend(
    runner: Runner, tmp_path: Path, how: str | None
) -> None:
    """A shell that exits while nobody listens is no shell without output."""
    go = tmp_path / "go"
    shell = (
        "stty -onlcr -echo; echo ready; read -r line; "
        f"while ! [ -e {go} ]; do sleep 0.02; done; echo last $line"
    )
    with patch.object(TerminalManager, "_shell", lambda _: ["bash", "-c", shell]):
        terminal_id = await _start(runner)
    result = Path(guest_control_path(f"terminal:{terminal_id}"), "exit")
    await _until(runner, terminal_id, b"ready\n")
    await _type(runner, terminal_id, "words\n")
    await runner.disconnect()
    go.touch()
    await eventually(result.exists, timeout=10)
    if how is not None:
        await runner.restart(getattr(runner, how))
    await asyncio.sleep(0.2)
    assert runner.service.terminal_manager.belongs_to(terminal_id, WORKSPACE)

    await runner.connect()

    await eventually(lambda: bool(runner.backend.of("terminal:closed")), timeout=10)
    assert _shown(runner, terminal_id) == b"ready\nlast words\n"
    [closed] = runner.backend.of("terminal:closed")
    assert closed["reason"] == "exited"
    assert await _store(runner).records() == []


async def test_a_shell_that_exits_while_the_runner_is_away_is_reported(
    runner: Runner,
) -> None:
    terminal_id = await _start(runner)
    await _until(runner, terminal_id, b"ready\n")
    pid = pid_of(Path(guest_control_path(f"terminal:{terminal_id}")))

    async def end() -> None:
        await runner.kill()
        kill(pid)

    await runner.restart(end)
    await eventually(lambda: bool(runner.backend.of("terminal:closed")), timeout=10)

    assert [event["reason"] for event in runner.backend.of("terminal:closed")] == [
        "exited"
    ]
    assert not (await _attach(runner, terminal_id))["ok"]
    assert await _store(runner).records() == []


async def test_a_terminal_without_a_client_ends_although_the_runner_was_away(
    runner: Runner,
) -> None:
    terminal_id = await _start(runner)
    pid = pid_of(Path(guest_control_path(f"terminal:{terminal_id}")))
    store = _store(runner)

    def away(seconds: float) -> Callable[[], Awaitable[None]]:
        async def end() -> None:
            await runner.stop()
            last = time.time() - seconds
            await store.save_times([(terminal_id, last, last)])

        return end

    await runner.restart(away(800))
    assert (await _attach(runner, terminal_id))["ok"]
    await runner.restart(runner.stop)
    [record] = await store.records()
    assert record.attached_at > time.time() - 60, "attaching renewed it"
    await runner.restart(away(900))

    await eventually(lambda: not is_running(pid), timeout=10)
    refused = await _attach(runner, terminal_id)
    assert refused["code"] == "unknown"
    # The backend's next renewal tells it.
    await runner.ask(
        "terminal:renew",
        terminals=[{"terminal_id": terminal_id, "workspace_id": str(WORKSPACE)}],
    )
    assert runner.backend.of("terminal:closed")[-1]["terminal_id"] == terminal_id


async def _die_while_starting(runner: Runner) -> None:
    """Start a terminal; the runner dies after the guest has opened it."""
    reached = asyncio.Event()

    async def die(*_: object, **__: object) -> None:
        reached.set()
        await asyncio.Event().wait()

    with patch.object(runner.runtime, "attach_pty", die):
        ask = runner.ask("task:start_terminal", task_id="task", owner="alice")
        starting = asyncio.create_task(ask)
        await asyncio.wait_for(reached.wait(), 10)
        await runner.restart(runner.kill)
    starting.cancel()
    await asyncio.gather(starting, return_exceptions=True)
    assert runner.backend.of("terminal:started") == []


async def test_a_start_nobody_asks_for_again_leaves_no_terminal(
    runner: Runner,
) -> None:
    await _die_while_starting(runner)

    terminal = runner.service.terminal_manager._terminals["task"]
    pid = pid_of(Path(terminal.record.control_path))
    terminal.attached_at -= 900
    await runner.service.terminal_manager.expire_terminals()
    assert not is_running(pid)
    assert [each["terminal_id"] for each in runner.backend.of("terminal:closed")] == [
        "task"
    ]


async def test_a_start_the_runner_did_not_survive_goes_on_with_the_next_process(
    runner: Runner,
) -> None:
    """The backend asks again; the client gets the terminal and all its output."""
    await _die_while_starting(runner)
    await _until(runner, "task", b"ready\n")
    [record] = await _store(runner).records()
    pid = pid_of(Path(record.control_path))
    # Nobody was in the terminal's room for that.
    runner.backend.events.clear()

    await runner.ask("task:start_terminal", task_id="task", owner="alice")

    await _type(runner, "task", "one\n")
    await _until(runner, "task", b"ready\n1 one\n")
    [(event, started), *_] = runner.backend.events
    assert (event, started["position"]) == ("terminal:started", 0)
    assert pid_of(Path(record.control_path)) == pid
    assert [each.terminal_id for each in await _store(runner).records()] == ["task"]


async def test_a_terminal_of_the_guest_before_is_not_taken_over(
    runner: Runner,
) -> None:
    terminal_id = await _start(runner)
    pid = pid_of(Path(guest_control_path(f"terminal:{terminal_id}")))

    async def replace_guest() -> None:
        await runner.kill()
        await _store(runner)._db.call(
            lambda db: db.execute("UPDATE terminals SET instance_id='before'")
        )

    with patch.object(
        runner.runtime, "close_managed_process", AsyncMock(return_value=True)
    ) as close:
        await runner.restart(replace_guest)
        await eventually(lambda: close.await_count == 1)
    close.assert_awaited_once_with(
        "before", guest_control_path(f"terminal:{terminal_id}")
    )
    assert is_running(pid)
    assert (await _attach(runner, terminal_id))["code"] == "unknown"
