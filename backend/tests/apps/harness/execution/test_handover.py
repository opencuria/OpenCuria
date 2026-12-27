"""Tests for the port through which a worker gives its runs away and gets others."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from structlog.testing import capture_logs

from apps.harness.execution.handover import WorkerHandover
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage
from apps.harness.repositories.run_handover import (
    RUN_READY_SIGNAL,
    RunHandoverRepository,
)
from apps.harness.runs.handover import RunHandovers
from common.wake_signals import wake_signals
from tests.apps.harness.support.helpers import acreate_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)

NEVER = 600.0


class Post:
    """A worker's handover whose runs are played by a double."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.worker_id = uuid.uuid4()
        self.runs = Mock(spec=RunHandovers)
        self.runs.adopt_ready = AsyncMock()
        self.runs.join = AsyncMock()
        self.opened: list[WorkerHandover] = []

    def open(self, *, interval: float = NEVER) -> WorkerHandover:
        """Return the handover; it looks for runs every *interval* seconds."""
        handover = WorkerHandover(self.runs, self.worker_id, interval=interval)
        self.opened.append(handover)
        return handover

    async def run(self, worker_id: uuid.UUID) -> HarnessRun:
        """Return a run that *worker_id* drives."""
        session = await acreate_session(self.workspace)
        answer = await HarnessMessage.objects.acreate(
            session=session, role="assistant", position=1
        )
        return await HarnessRun.objects.acreate(
            organization_id=session.organization_id,
            session=session,
            assistant_message=answer,
            harness_id="native",
            status="running",
            owner_token=uuid.uuid4(),
            worker_id=worker_id,
        )


@pytest.fixture
async def post(harness_workspace: Any) -> AsyncGenerator[Post]:
    post = Post(harness_workspace)
    yield post
    for handover in post.opened:
        await handover.stop()


async def _marked(run: HarnessRun, status: str) -> None:
    async def noted() -> bool:
        await run.arefresh_from_db()
        return run.handover_status == status

    await poll_until(noted)


async def test_a_request_reaches_the_runs_at_once_and_is_noted_on_them(post):
    handover = post.open()
    ours, other = await post.run(post.worker_id), await post.run(uuid.uuid4())
    handover.request(delay=600)
    post.runs.request.assert_called_once_with(delay=600)
    await _marked(ours, "requested")
    assert ours.handover_requested_at is not None
    handover.withdraw()
    post.runs.withdraw.assert_called_once_with()
    await _marked(ours, "")
    await other.arefresh_from_db()
    assert other.handover_status == ""


async def test_the_last_word_is_what_stays_noted(post, monkeypatch):
    """However long the database takes for the first one."""
    run, release = await post.run(post.worker_id), asyncio.Event()
    loop, mark = asyncio.get_running_loop(), RunHandoverRepository.mark_requested

    def slowly(worker_id: uuid.UUID) -> int:
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(5)
        return mark(worker_id)

    monkeypatch.setattr(RunHandoverRepository, "mark_requested", staticmethod(slowly))
    handover = post.open()
    handover.request(delay=600)
    await asyncio.sleep(0)
    handover.withdraw()
    release.set()
    marking = handover._marking
    assert marking is not None
    await marking
    await run.arefresh_from_db()
    assert run.handover_status == ""


async def test_a_note_that_cannot_be_written_stops_nothing(post, monkeypatch):
    monkeypatch.setattr(
        RunHandoverRepository, "mark_requested", Mock(side_effect=OSError("away"))
    )
    handover = post.open()
    with capture_logs() as logs:
        handover.request(delay=0)
        await poll_until(lambda: logs)
    assert logs[0]["event"] == "harness_run_handover_not_marked"
    post.runs.request.assert_called_once_with(delay=0)
    await handover.join()
    post.runs.join.assert_awaited_once_with()


async def test_waiting_runs_are_taken_over_from_the_start_on_and_when_told(post):
    handover = post.open()
    await handover.start()
    await handover.start()  # One look at a time, however often it is asked.
    await poll_until(lambda: post.runs.adopt_ready.await_count == 1)
    await sync_to_async(wake_signals().notify)(RUN_READY_SIGNAL)
    await poll_until(lambda: post.runs.adopt_ready.await_count == 2)
    await asyncio.sleep(0.02)
    assert post.runs.adopt_ready.await_count == 2


async def test_it_looks_again_without_a_signal_and_after_a_failure(post):
    failures = [OSError("away")]

    async def look() -> None:
        if failures:
            raise failures.pop()

    post.runs.adopt_ready.side_effect = look
    handover = post.open(interval=0.01)
    with capture_logs() as logs:
        await handover.start()
        await poll_until(lambda: post.runs.adopt_ready.await_count >= 3)
    assert [log["event"] for log in logs] == ["harness_run_adoption_look_failed"]


async def test_a_stopped_worker_takes_nothing_over_and_can_begin_again(post):
    handover = post.open(interval=0.01)
    await handover.stop()  # It never started.
    await handover.start()
    await poll_until(lambda: post.runs.adopt_ready.await_count)
    await handover.stop()
    seen = post.runs.adopt_ready.await_count
    await asyncio.sleep(0.03)
    assert post.runs.adopt_ready.await_count == seen
    await handover.start()
    await poll_until(lambda: post.runs.adopt_ready.await_count > seen)


async def test_a_stop_waits_for_the_run_that_is_being_taken_over(post):
    taking, taken = asyncio.Event(), asyncio.Event()

    async def adopt() -> None:
        taking.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            taken.set()

    post.runs.adopt_ready.side_effect = adopt
    handover = post.open()
    await handover.start()
    await taking.wait()
    await handover.stop()
    assert taken.is_set()


async def test_a_stop_that_is_cut_short_ends(post):
    """Whoever gives a stop some seconds is not kept waiting for longer."""
    taking = asyncio.Event()

    async def adopt() -> None:
        taking.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.3)

    post.runs.adopt_ready.side_effect = adopt
    handover = post.open()
    await handover.start()
    await taking.wait()
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(handover.stop(), 0.01)
