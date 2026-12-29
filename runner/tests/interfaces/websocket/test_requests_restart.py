"""Requests across restarts of the runner: nothing runs twice, nothing gets lost."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from src.runtime.base import GuestCommand
from src.runtime.guest_paths import guest_control_path
from src.runtime.managed_process import ProcessLaunch
from src.services import harness_exec, process_endings
from src.services.sessions.background import guest
from tests.support.guest import is_running, process_state, run_program
from tests.support.restarts import Runner
from tests.support.streams import ManagedProcessRuntime
from tests.support.waiting import eventually

RESULT = "harness:exec_wait_result"


@pytest.fixture(autouse=True)
def short_pauses() -> Iterator[None]:
    with (
        patch.object(harness_exec, "_FIRST_RETRY", 0.01),
        patch.object(process_endings, "_FIRST_RETRY", 0.01),
    ):
        yield


class Command:
    """A command that counts its runs and ends when the test wants it to."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.request: dict[str, Any] = {
            "request_id": "r1",
            "command": (
                "echo x >> runs; while ! [ -e go ]; do sleep 0.02; done; "
                "echo out; echo err >&2; exit 7"
            ),
            "workdir": str(directory),
            "timeout": 60,
        }

    @property
    def runs(self) -> int:
        """Return how often the command was started."""
        runs = self.directory / "runs"
        return len(runs.read_text().splitlines()) if runs.exists() else 0

    async def start(self, runner: Runner) -> asyncio.Task[Any]:
        """Send the request and return once the command runs."""
        asked = asyncio.create_task(runner.ask("harness:exec_wait", **self.request))
        await eventually(lambda: self.runs > 0)
        return asked

    def finish(self) -> None:
        """Let the command come to its end."""
        (self.directory / "go").touch()

    async def status(self) -> str:
        """Return what the guest knows of the command."""
        return (await process_state(guest_control_path("command:r1"))).status


@pytest.fixture
def command(tmp_path: Path) -> Command:
    return Command(tmp_path)


@pytest.mark.parametrize("how", ["stop", "kill"])
async def test_a_command_runs_once_and_answers_until_it_is_confirmed(
    runner: Runner, command: Command, how: str
) -> None:
    end = getattr(runner, how)
    await command.start(runner)
    await runner.restart(end)
    copy = asyncio.create_task(runner.ask("harness:exec_wait", **command.request))
    await runner.restart(end)
    await copy
    assert runner.backend.of(RESULT) == []
    command.finish()
    await eventually(lambda: bool(runner.backend.of(RESULT)))

    # Nobody confirmed the result, so the next process has it, too.
    await runner.restart(end)
    await eventually(lambda: len(runner.backend.of(RESULT)) == 2)
    result = {
        **runner.identity,
        "request_id": "r1",
        "exit_code": 7,
        "stdout": "out\n",
        "stderr": "err\n",
    }
    assert runner.backend.of(RESULT) == [result] * 2

    await runner.ask("request:ack", request_ids=["r1"])
    assert await command.status() != "running"
    await runner.restart(end)
    assert await runner.service.harness.adopt_commands() == []
    assert runner.backend.of(RESULT) == [result] * 2
    assert command.runs == 1


async def _die_before_the_start(runner: Runner, command: Command) -> None:
    """Restart the runner after it recorded the request, before the guest got it."""
    reached = asyncio.Event()

    async def die(*_: object) -> None:
        reached.set()
        await asyncio.Event().wait()

    with patch.object(runner.runtime, "start_command", die):
        ask = runner.ask("harness:exec_wait", **command.request)
        asked = asyncio.create_task(ask)
        await asyncio.wait_for(reached.wait(), 10)
        [record] = await runner.service.harness.adopt_commands()
        assert record.request_id == "r1"
        await runner.restart(runner.kill)
    await asked


async def test_a_command_that_never_started_is_started_by_the_repeated_request(
    runner: Runner, command: Command
) -> None:
    await _die_before_the_start(runner, command)
    await eventually(lambda: not runner.interface._requests.running())
    assert (command.runs, runner.backend.of(RESULT)) == (0, [])

    command.finish()
    await runner.ask("harness:exec_wait", **command.request)
    [result] = runner.backend.of(RESULT)
    assert (result["exit_code"], command.runs) == (7, 1)


async def test_a_copy_is_not_lost_while_the_guest_is_asked_for_the_command(
    runner: Runner, command: Command
) -> None:
    """The backend repeats a request only once, as soon as it is connected."""
    asked, answer = asyncio.Event(), asyncio.Event()
    attach = runner.runtime.attach_process

    async def attach_late(*args: Any) -> Any:
        asked.set()
        await answer.wait()
        return await attach(*args)

    with patch.object(runner.runtime, "attach_process", attach_late):
        await _die_before_the_start(runner, command)
        await asyncio.wait_for(asked.wait(), 10)
        copies = [
            asyncio.create_task(runner.ask("harness:exec_wait", **command.request))
            for _ in range(3)
        ]
        await asyncio.sleep(0.05)
        command.finish()
        answer.set()
        await asyncio.gather(*copies)

    [result] = runner.backend.of(RESULT)
    assert (result["exit_code"], command.runs) == (7, 1)


async def test_a_command_the_dead_runner_started_is_not_started_again(
    runner: Runner, command: Command
) -> None:
    """The runner died after the guest had started it and before it knew that."""
    launch = runner.runtime._launch

    async def die(instance_id: str, launched: ProcessLaunch) -> None:
        await launch(instance_id, launched)
        await asyncio.Event().wait()

    with patch.object(runner.runtime, "_launch", die):
        await command.start(runner)
        await runner.restart(runner.kill)
    command.finish()
    await runner.ask("harness:exec_wait", **command.request)
    await eventually(lambda: bool(runner.backend.of(RESULT)))
    assert {each["exit_code"] for each in runner.backend.of(RESULT)} == {7}
    assert command.runs == 1


@pytest.mark.parametrize("how", ["stop", "kill"])
async def test_a_cancel_reaches_the_command_of_an_earlier_process(
    runner: Runner, command: Command, how: str
) -> None:
    await command.start(runner)
    await runner.restart(getattr(runner, how))
    assert await command.status() == "running"

    await runner.ask("harness:cancel", request_id="r1")
    assert await command.status() != "running"
    assert await runner.service.harness.adopt_commands() == []
    command.finish()
    await runner.ask("harness:exec_wait", **command.request)
    assert (runner.backend.of(RESULT), command.runs) == ([], 1)


async def test_a_cancel_the_guest_did_not_hear_is_repeated_by_the_next_process(
    runner: Runner, command: Command
) -> None:
    await command.start(runner)
    runner.runtime.fail_close = True
    with patch.object(harness_exec, "_END_TIMEOUT", 0.05):
        await runner.ask("harness:cancel", request_id="r1")
    assert await command.status() == "running"
    await runner.restart(runner.kill)
    runner.runtime.fail_close = False
    await eventually(lambda: not runner.service.harness._endings._tasks, timeout=10)
    assert await command.status() != "running"
    assert runner.backend.of(RESULT) == []


async def test_a_command_does_not_outlive_its_time_with_the_runner_away(
    runner: Runner, command: Command
) -> None:
    command.request["timeout"] = 1
    await command.start(runner)
    await runner.kill()
    await asyncio.sleep(1)
    with patch.object(harness_exec, "_LATE_RESULT", 0.05):
        await runner.restart(AsyncMock())
        await eventually(lambda: bool(runner.backend.of(RESULT)))
    [result] = runner.backend.of(RESULT)
    assert result["error"] == "Execution timed out"
    assert await command.status() != "running"


async def test_a_command_whose_guest_restarted_is_interrupted(
    runner: Runner, command: Command
) -> None:
    await command.start(runner)
    await runner.kill()
    runner._start()
    runner.service.registry._cache.clear()
    await runner.interface._take_over()
    await eventually(lambda: bool(runner.backend.of(RESULT)))
    [result] = runner.backend.of(RESULT)
    assert result["code"] == "interrupted"
    assert await runner.service.harness.adopt_commands() == []


async def test_only_what_does_no_harm_runs_again_after_a_restart(
    runner: Runner,
) -> None:
    """A copy of a request whose effect nobody knows is answered with that."""
    push = {"request_id": "push", "operation": "push", "repo_path": "/workspace/r"}
    diff = {"request_id": "diff", "operation": "working_diff", "repo_path": "/w"}
    runs: list[str] = []

    async def hang(*arguments: object, **_: object) -> dict[str, Any]:
        runs.append(str(arguments[1]))
        await asyncio.Event().wait()
        return {}

    def hold(runner: Runner) -> None:
        runner.service.git.execute_git_operation = hang

    hold(runner)
    asked = [
        asyncio.create_task(runner.ask("git:operation", **push)),
        asyncio.create_task(runner.ask("git:operation", **diff)),
    ]
    await eventually(lambda: len(runs) == 2)
    await runner.restart(runner.kill)
    await asyncio.wait(asked)
    hold(runner)
    runs.clear()

    await runner.ask("git:operation", **push)
    again = asyncio.create_task(runner.ask("git:operation", **diff))
    await eventually(lambda: bool(runs))
    [pushed] = runner.backend.of("git:operation_result")
    assert (pushed["code"], pushed["request_id"]) == ("interrupted", "push")
    assert runs == ["working_diff"]
    await runner.ask("harness:cancel", request_id="diff")
    await again


async def test_a_background_process_whose_start_was_not_answered_is_found_again(
    runner: Runner, tmp_path: Path
) -> None:
    processes = tmp_path / "processes"
    start = {
        "request_id": "start",
        "command": f"echo $$ >> {tmp_path / 'pids'}; exec sleep 60",
        "process_id": "p1",
        "log_path": f"{processes}/p1_r1.log",
        "exit_path": f"{processes}/p1_r1.exit",
        "workdir": str(tmp_path),
    }
    answered = False

    async def run(_: str, command: GuestCommand) -> tuple[int, str]:
        code, output, _errors = await run_program(command.argv)
        if not answered and "setsid" in command.argv[-1]:
            await asyncio.Event().wait()
        return code, output

    with (
        patch.object(guest, "BACKGROUND_PROCESS_DIR", str(processes)),
        patch.object(ManagedProcessRuntime, "_run_command", staticmethod(run)),
    ):
        asked = asyncio.create_task(runner.ask("harness:process_start", **start))
        await eventually((tmp_path / "pids").exists)
        await runner.restart(runner.kill)
        await asyncio.wait({asked})
        answered = True

        await runner.ask("harness:process_start", **start)
        [started] = runner.backend.of("harness:process_start_result")
        assert started["status"] == "running"
        await runner.ask("harness:process_stop", request_id="stop", process_id="p1")
    [stopped] = runner.backend.of("harness:process_stop_result")
    assert stopped["stopped"] is True
    [pid] = (tmp_path / "pids").read_text().split()
    assert not is_running(int(pid))


async def test_a_backend_that_comes_back_gets_what_happened_meanwhile(
    runner: Runner, command: Command
) -> None:
    await command.start(runner)
    runner.backend.away = True
    command.finish()
    await eventually(lambda: bool(runner.interface._requests.replies()))
    assert runner.backend.of(RESULT) == []

    runner.backend.away = False
    await runner.interface._connected()
    [result] = runner.backend.of(RESULT)
    assert (result["exit_code"], command.runs) == (7, 1)
