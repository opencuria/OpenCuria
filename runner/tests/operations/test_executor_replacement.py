"""An update replaces the runner: images wait, the rest ends, nothing is lost."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.support.interface import command
from tests.support.operations import (
    BUILD,
    CAPTURE,
    SECRET,
    STOP,
    OperationProcess,
)
from tests.support.waiting import eventually


def _is_stored(state: Path, text: str) -> bool:
    files = [path for path in state.iterdir() if path.is_file()]
    assert files
    return any(text.encode() in path.read_bytes() for path in files)


@pytest.fixture
def start(tmp_path: Path) -> Callable[[], OperationProcess]:
    return lambda: OperationProcess(tmp_path)


async def test_images_wait_while_an_update_does_and_start_once_it_is_over(
    start: Callable[[], OperationProcess],
) -> None:
    runner = start()
    await runner.executor.hold_images(hold=True)
    for operation_id, event in (("build", BUILD), ("capture", CAPTURE)):
        await runner.deliver(event, operation_id)
        # The backend repeats what it hears nothing of.
        await runner.deliver(event, operation_id)
    await runner.deliver(STOP, "stop")

    await eventually(lambda: runner.started == ["stop"])
    assert runner.executor.images_running == 0
    # To the backend they live: it neither repeats nor gives them up.
    assert await runner.heard_of() == {"build", "capture", "stop"}
    answer = await runner.executor.inspect(command("build", "at-build"))
    assert (answer["status"], answer["execution_finished"]) == ("running", False)

    await runner.executor.hold_images(hold=False)
    await eventually(lambda: len(runner.started) == 3)
    assert runner.started[1:] == ["build", "capture"]
    assert runner.executor.images_running == 2
    runner.let_end("build", "capture", "stop")
    await eventually(lambda: set(runner.told()) == {"build", "capture", "stop"})
    assert runner.executor.images_running == 0


async def test_another_command_for_the_target_of_a_waiting_image_is_not_taken(
    start: Callable[[], OperationProcess],
) -> None:
    runner = start()
    await runner.executor.hold_images(hold=True)
    await runner.deliver(CAPTURE, "capture")
    await runner.executor.execute(STOP, command("stop", "at-capture"))
    assert runner.started == []
    assert runner.journal.lookup("stop") is None


async def test_the_next_process_runs_what_waited_when_the_runner_stopped(
    start: Callable[[], OperationProcess], tmp_path: Path
) -> None:
    first = start()
    await first.executor.hold_images(hold=True)
    await first.deliver(BUILD, "build")
    await first.executor.drain(1)
    # Silence makes the backend deliver it again.
    assert await first.heard_of() == set()
    await first.executor.hold_images(hold=False)
    await first.deliver(BUILD, "build")
    assert first.started == []
    first.journal.close()
    assert not await asyncio.to_thread(_is_stored, tmp_path, SECRET)

    second = start()
    second.let_end("build")
    await second.deliver(BUILD, "build")
    await eventually(lambda: second.told() == ["build"])


async def test_a_running_build_ends_and_its_result_is_told_although_images_wait(
    start: Callable[[], OperationProcess],
) -> None:
    runner = start()
    await runner.deliver(BUILD, "build")
    await runner.executor.hold_images(hold=True)
    assert (runner.executor.images_running, runner.executor.others_running) == (
        1,
        False,
    )
    await runner.deliver(BUILD, "build")
    runner.let_end("build")
    await eventually(lambda: "build" in runner.told())
    # Known already: a copy gets its result instead of waiting.
    runner.sent.clear()
    await runner.deliver(BUILD, "build")
    assert "build" in runner.told()
    assert runner.started == ["build"]


async def test_a_stop_waits_for_short_operations_and_not_for_images(
    start: Callable[[], OperationProcess],
) -> None:
    runner = start()
    await runner.deliver(BUILD, "build")
    await runner.deliver(STOP, "stop")
    await eventually(lambda: runner.started == ["build", "stop"])
    assert runner.executor.others_running
    stopping = asyncio.create_task(runner.executor.drain(20))
    await asyncio.sleep(0.1)
    assert not stopping.done()
    # Nothing new is taken, and what is not taken leaves no trace.
    await runner.deliver(STOP, "late")
    assert runner.started == ["build", "stop"]
    assert runner.journal.lookup("late") is None

    runner.let_end("stop")
    await asyncio.wait_for(stopping, 5)
    assert runner.told() == ["stop"]
    assert runner.executor.images_running == 1
    runner.let_end("build")


async def test_a_stop_does_not_wait_for_long(
    start: Callable[[], OperationProcess],
) -> None:
    runner = start()
    await runner.deliver(STOP, "stop")
    await asyncio.wait_for(runner.executor.drain(0.05), 5)
    # The next process finds it unfinished and settles it.
    assert [op_id for op_id, _ in runner.journal.unfinished()] == ["stop"]
    runner.let_end("stop")
    await eventually(lambda: runner.told() == ["stop"])
