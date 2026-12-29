"""Scheduled work whose worker is stopped before its run began: the next one does it."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from django.utils import timezone
from typing_extensions import override

from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.scheduled_messages import ScheduledMessageRepository
from apps.harness.scheduled_messages.service import ScheduledMessageService
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.messages import ScheduledMessageDispatcher
from apps.scheduled_tasks.services.scheduler import (
    ScheduledTaskScheduler,
    SchedulerTiming,
)
from tests.apps.harness.support.helpers import poll_until
from tests.apps.scheduled_tasks.launch_fixtures import (
    HarnessStub,
    Launch,
    RunnerStub,
    make_message,
)

pytestmark = pytest.mark.django_db(transaction=True)


class Workspaces(RunnerStub):
    """A runner whose workspaces are stopped and start when they are told to."""

    def __init__(self) -> None:
        self.status = "stopped"
        self.starting = asyncio.Event()
        self.go_on = asyncio.Event()

    @override
    def get_workspace_launch_state(self, workspace_id, /):
        return Launch(self.status)

    @override
    def has_active_access(self, user_id, workspace_id, /, *, organization_id, access):
        return True

    @override
    async def resume_workspace(self, workspace_id, /):
        self.starting.set()
        await self.go_on.wait()
        self.status = "running"

    @override
    async def touch_workspace_activity(self, workspace_id, /):
        return None


class Chats(HarnessStub):
    """The harness: it notes what it was asked to start."""

    def __init__(self) -> None:
        super().__init__()
        self.started: list[str] = []

    @override
    def create_session(self, request):
        return HarnessSession.objects.create(
            workspace_id=request.workspace_id,
            organization_id=request.organization_id,
            title=request.title,
        )

    @override
    def is_running(self, session_id):
        return False

    @override
    async def start_run(self, session, prompt, options):
        self.started.append(prompt)
        message = make_message(session=session, role="assistant")
        await message.asave()
        return message


class Worker:
    """The scheduled work of one execution worker."""

    def __init__(self) -> None:
        self.runner, self.chats = Workspaces(), Chats()
        self.launcher = ScheduledRunLauncher(runner=self.runner, harness=self.chats)
        messages = ScheduledMessageService(emit=self._unseen)
        self.scheduler = ScheduledTaskScheduler(
            launcher=self.launcher,
            messages=ScheduledMessageDispatcher(self.launcher, messages=messages),
            timing=SchedulerTiming(dispatch=0.01, lease_retry=0.01, lease_renew=5),
        )

    @staticmethod
    async def _unseen(*_event: object) -> None:
        """Nobody looks at the chats here."""


@pytest.fixture(params=["task", "message"])
def due(request, scheduled_run_setup) -> Callable[[], Awaitable[object]]:
    """Return what makes a one-time task or a message of a chat due now."""
    org, owner, _, workspace, task = scheduled_run_setup

    async def make_due() -> object:
        now = timezone.now() - timedelta(seconds=1)
        if request.param == "task":
            await ScheduledTask.objects.filter(id=task.id).aupdate(
                recurrence="once", run_date=now.date(), next_run_at=now, prompt="Do it"
            )
            return task
        chat = await HarnessSession.objects.acreate(
            workspace=workspace, organization_id=org.id, created_by=owner
        )
        return await HarnessScheduledMessage.objects.acreate(
            session=chat, created_by=owner, prompt="Do it", send_at=now
        )

    return make_due


async def _done_by_the_next_worker() -> None:
    """Let another worker go on: it does the work, once."""
    worker = Worker()
    worker.runner.status = "running"
    await worker.scheduler.start()
    try:
        await poll_until(lambda: worker.chats.started and not worker.scheduler.busy)
        await asyncio.sleep(0.05)
    finally:
        await worker.scheduler.stop()
    assert worker.chats.started == ["Do it"]
    assert not await HarnessScheduledMessage.objects.aexists()
    runs = [run.status async for run in ScheduledTaskRun.objects.all()]
    assert runs in (["running"], [])


async def test_a_launch_whose_workspace_still_starts_is_left_to_the_next_worker(due):
    await due()
    worker = Worker()
    await worker.scheduler.start()
    await asyncio.wait_for(worker.runner.starting.wait(), 5)
    await worker.scheduler.stop()
    assert worker.chats.started == []
    await _done_by_the_next_worker()


async def test_what_is_claimed_while_the_worker_is_replaced_is_launched(
    due, monkeypatch
):
    """The database claims it although nobody waits for that any more."""
    await due()
    loop, claiming = asyncio.get_running_loop(), asyncio.Event()
    draining = asyncio.Event()

    def held(claim):
        def wait_and_claim(*args, **kwargs):
            loop.call_soon_threadsafe(claiming.set)
            asyncio.run_coroutine_threadsafe(draining.wait(), loop).result(5)
            return claim(*args, **kwargs)

        return staticmethod(wait_and_claim)

    kind = ScheduledTaskRepository, "claim"
    if await HarnessScheduledMessage.objects.aexists():
        kind = ScheduledMessageRepository, "claim_due"
    monkeypatch.setattr(*kind, held(getattr(*kind)))
    worker = Worker()
    worker.runner.status = "running"
    await worker.scheduler.start()
    await asyncio.wait_for(claiming.wait(), 5)
    drain = asyncio.create_task(worker.scheduler.drain())
    await asyncio.sleep(0.01)
    draining.set()
    await drain
    await worker.scheduler.finish_launches()
    assert worker.chats.started == ["Do it"]


async def test_no_more_is_claimed_than_can_be_launched(scheduled_run_setup):
    """The others stay due and count as missed after their time only."""
    *_, workspace, task = scheduled_run_setup
    now = timezone.now()

    async def another(name: str, next_run_at: datetime) -> None:
        await ScheduledTask.objects.acreate(
            organization_id=task.organization_id,
            owner_id=task.owner_id,
            workspace=workspace,
            name=name,
            prompt=name,
            recurrence="once",
            run_date=next_run_at.date(),
            local_time="09:00",
            next_run_at=next_run_at,
        )

    for number in range(3):
        await another(f"late {number}", now - timedelta(minutes=3 - number))
    claimed: list[str] = []
    launcher = Worker().launcher
    for limit in (2, 0, 2):
        await launcher.dispatch_due(
            now=now, on_claim=lambda task, *_run: claimed.append(task.name), limit=limit
        )
        assert len(claimed) == (3 if claimed[2:] else 2)
    assert claimed == ["late 0", "late 1", "late 2"]
    await another("missed", now - timedelta(hours=1))
    launched = Mock()
    await launcher.dispatch_due(now=now, on_claim=launched, limit=0)
    launched.assert_not_called()
    missed = await ScheduledTaskRun.objects.aget(scheduled_task__name="missed")
    assert missed.reason == "missed_occurrence"
