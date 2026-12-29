"""Which runs a process drives, and letting go of the ones it lost."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from apps.harness.engines.runs import RunOwnership
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.runs.local_runs import LocalRuns
from apps.harness.runs.state import RunRegistry


def _ownership() -> RunOwnership:
    return RunOwnership(HarnessRun(id=uuid.uuid4(), owner_token=uuid.uuid4()))


class Process:
    """The registry of one execution process with tasks that never end."""

    def __init__(self) -> None:
        self.registry = RunRegistry()
        self.cancelled: list[str] = []
        self.runs = LocalRuns(self.registry, self.cancelled.append)
        self.tasks: list[asyncio.Task[Any]] = []

    def drive(self, key: str, **context: object) -> RunOwnership | None:
        self.registry.attach_context(key, {"message_id": f"m-{key}", **context})
        task = asyncio.create_task(asyncio.Event().wait())
        self.tasks.append(task)
        self.registry.start_execution(key, task)
        ownership = context.get("ownership")
        return ownership if isinstance(ownership, RunOwnership) else None


@pytest.fixture
async def process() -> AsyncIterator[Process]:
    process = Process()
    yield process
    for task in process.tasks:
        task.cancel()
    await asyncio.gather(*process.tasks, return_exceptions=True)


async def test_the_driven_runs_are_known_with_their_tokens(process) -> None:
    assert process.runs.owned() == {}
    assert not process.runs.busy
    first, second = _ownership(), _ownership()
    process.drive("a", ownership=first)
    process.drive("b", ownership=second)
    process.drive("projection")
    assert process.runs.owned() == {
        first.run_id: first.owner_token,
        second.run_id: second.owner_token,
    }
    assert process.runs.busy


async def test_an_admission_counts_before_its_run_exists(process) -> None:
    task = asyncio.current_task()
    assert task is not None
    process.registry.begin_admission("a", task)
    assert process.runs.busy
    assert process.runs.owned() == {}
    process.registry.release_admission("a")
    assert not process.runs.busy


async def test_only_lost_runs_are_cancelled_and_not_renewed_again(process) -> None:
    lost, kept = _ownership(), _ownership()
    process.drive("lost", ownership=lost)
    process.drive("kept", ownership=kept)
    process.runs.lose({lost.run_id, uuid.uuid4()})
    assert process.cancelled == ["lost"]
    assert lost.lost
    assert not kept.lost
    assert process.runs.owned() == {kept.run_id: kept.owner_token}
    # It is still being ended here.
    assert process.runs.busy


async def test_a_run_whose_write_was_refused_is_ended_too(process) -> None:
    """The engine itself ignores a failed update of the timeline."""
    refused, kept = _ownership(), _ownership()
    process.drive("refused", ownership=refused)
    process.drive("kept", ownership=kept)
    process.runs.end_lost()
    assert process.cancelled == []
    refused.fence.lost = True
    process.runs.end_lost()
    assert process.cancelled == ["refused"]


async def test_a_session_without_a_run_task_is_not_owned(process) -> None:
    """Its context may outlive the task while a stop is pending."""
    process.registry.attach_context("a", {"ownership": _ownership()})
    assert process.runs.owned() == {}


async def test_the_fence_of_a_projected_subagent_is_its_ancestors(process) -> None:
    root, child, nested = (uuid.uuid4() for _ in range(3))
    ownership = _ownership()
    process.drive(str(root), ownership=ownership)
    process.drive(str(child), external_parent_session_id=str(root))
    process.drive(str(nested), external_parent_session_id=str(child))
    for session_id in (root, child, nested):
        assert process.runs.fence_of(session_id) is ownership.fence
    assert process.runs.fence_of(uuid.uuid4()) is None
    # Ids that name each other in a circle end nowhere.
    process.drive("x", external_parent_session_id="y")
    process.drive("y", external_parent_session_id="x")
    circle = uuid.uuid4()
    process.drive(str(circle), external_parent_session_id="x")
    assert process.runs.fence_of(circle) is None
