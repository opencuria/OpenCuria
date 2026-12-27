"""Waiting for the lease, working while it is held and letting it go."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.execution import recovery_worker
from apps.harness.execution.recovery_worker import HarnessRecoveryWorker
from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.scheduled_tasks.models import ScheduledTaskRun
from apps.scheduled_tasks.services import scheduler as scheduler_module
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.messages import ScheduledMessageDispatcher
from apps.scheduled_tasks.services.scheduler import (
    MAX_LAUNCHES,
    ScheduledTaskScheduler,
    SchedulerTiming,
)
from tests.apps.harness.support.helpers import poll_until
from tests.apps.scheduled_tasks.launch_fixtures import StoreStub, make_task

FAST = SchedulerTiming(dispatch=0.005, lease_retry=0.005, lease_renew=0.005)
DUE = datetime(2025, 1, 1, 9, tzinfo=UTC)


async def _at_once() -> None:
    """Release without a delay."""


class LeaseTable:
    """What the database knows about the one lease."""

    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.free = True
        #: What a held lease answers to its renewal.
        self.renewal: Callable[[], bool] = lambda: True
        self.before_release: Callable[[], Awaitable[None]] = _at_once


class FakeLease:
    """One attempt to hold the lease."""

    def __init__(self, table: LeaseTable) -> None:
        self.table = table
        self.held = False

    async def acquire(self) -> bool:
        self.held, self.table.free = self.table.free, False
        if self.held:
            self.table.events.append("acquire")
        return self.held

    async def renew(self) -> bool:
        return self.table.renewal()

    async def release(self) -> None:
        await self.table.before_release()
        if self.held:
            self.held, self.table.free = False, True
            self.table.events.append("release")


class Repair:
    """The repair of lost runs; notes its start and stop."""

    def __init__(self, events: list[str]) -> None:
        self.events = events

    async def start(self) -> None:
        self.events.append("repair")

    async def stop(self) -> None:
        self.events.append("rest")


class World:
    """One scheduler with recorded collaborators."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.events: list[str] = []
        self.leases = LeaseTable(self.events)
        self.fail_recovery = False
        self.store = Store()
        self.launcher = Launcher(self)
        self.messages = Messages(self.launcher)
        monkeypatch.setattr(
            scheduler_module, "ScheduledTaskLease", lambda: FakeLease(self.leases)
        )
        self.scheduler = ScheduledTaskScheduler(
            launcher=self.launcher,
            timing=FAST,
            repair=Repair(self.events),
            lost_launches=self,
            messages=self.messages,
        )

    def recover_lost_launches(self) -> int:
        """Note the look for launches of workers that are gone."""
        self.events.append("recover")
        if self.fail_recovery:
            raise RuntimeError("the database is away")
        return 0

    async def seen(self, *expected: str) -> None:
        """Wait until the last events are *expected*."""
        await poll_until(lambda: tuple(self.events[-len(expected) :]) == expected)


class Store(StoreStub):
    """A store that records how claimed occurrences ended."""

    def __init__(self) -> None:
        self.updates: list[dict[str, object]] = []

    @override
    def update_run(self, run: ScheduledTaskRun, **fields: object) -> ScheduledTaskRun:
        self.updates.append(fields)
        return run


class Launcher(ScheduledRunLauncher):
    """A launcher with a script of due occurrences and a gate on launches."""

    def __init__(self, world: World) -> None:
        super().__init__(repository=world.store)
        self.world = world
        self.due = 0
        self.gate = asyncio.Event()
        self.launched = 0
        self.cancelled = 0

    @override
    async def reconcile_runs(self) -> None:
        self.world.events.append("reconcile")

    @override
    async def dispatch_due(
        self,
        *,
        now: datetime | None = None,
        on_claim: Any = None,
    ) -> None:
        self.world.events.append("dispatch")
        due, self.due = self.due, 0
        for _ in range(due):
            task = make_task(next_run_at=DUE)
            on_claim(task, DUE, ScheduledTaskRun(scheduled_task=task))

    @override
    async def dispatch_claimed(
        self, task: Any, scheduled_for: datetime, *, ledger: Any = None
    ) -> None:
        self.launched += 1
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


class Messages(ScheduledMessageDispatcher):
    """Chat messages that are due once."""

    def __init__(self, launcher: ScheduledRunLauncher) -> None:
        super().__init__(launcher)
        self.due: list[HarnessScheduledMessage] = []
        self.delivered: list[HarnessScheduledMessage] = []

    @override
    async def dispatch_due(self, *, now: Any = None, on_claim: Any = None) -> None:
        due, self.due = self.due, []
        for message in due:
            on_claim(message)

    @override
    async def deliver(
        self, message: HarnessScheduledMessage, *, now: datetime | None = None
    ) -> None:
        self.delivered.append(message)


@pytest.fixture
async def world(monkeypatch):
    world = World(monkeypatch)
    yield world
    world.launcher.gate.set()
    await world.scheduler.stop()


async def test_the_scheduler_waits_until_the_lease_is_free(world):
    """The previous worker may still hold it; that is no error."""
    world.leases.free = False
    await world.scheduler.start()
    await world.scheduler.start()
    await asyncio.sleep(0.03)
    assert world.events == []
    world.leases.free = True
    await poll_until(lambda: "dispatch" in world.events)
    # What lost workers left behind is repaired before anything new starts.
    assert world.events[:5] == ["acquire", "repair", "recover", "reconcile", "dispatch"]


async def test_draining_frees_the_lease_and_keeps_its_launches(world):
    world.launcher.due = 1
    await world.scheduler.start()
    await poll_until(lambda: world.launcher.launched == 1)
    await world.scheduler.drain()
    assert world.events[-2:] == ["rest", "release"]
    assert world.scheduler.busy
    assert world.launcher.cancelled == 0
    world.launcher.gate.set()
    await poll_until(lambda: not world.scheduler.busy)


async def test_the_launches_of_a_drained_scheduler_can_be_waited_for(world):
    world.launcher.due = 2
    await world.scheduler.start()
    await poll_until(lambda: world.launcher.launched == 2)
    await world.scheduler.drain()
    waiting = asyncio.create_task(world.scheduler.finish_launches())
    done, _ = await asyncio.wait({waiting}, timeout=0.02)
    assert not done
    world.launcher.gate.set()
    await asyncio.wait_for(waiting, 1)
    assert not world.scheduler.busy
    assert world.launcher.cancelled == 0


async def test_a_drained_scheduler_starts_again(world):
    """The installer went back to this worker."""
    await world.scheduler.start()
    await world.seen("dispatch")
    await world.scheduler.drain()
    await world.scheduler.start()
    await poll_until(lambda: world.events.count("acquire") == 2)


async def test_stopping_interrupts_the_launches(world):
    world.launcher.due = 2
    await world.scheduler.start()
    await poll_until(lambda: world.launcher.launched == 2)
    await world.scheduler.stop()
    assert world.launcher.cancelled == 2
    assert not world.scheduler.busy
    assert world.leases.free
    await world.scheduler.stop()


@pytest.mark.parametrize("failure", [False, True])
async def test_a_lost_lease_ends_the_work_until_it_is_held_again(world, failure):
    await world.scheduler.start()
    await poll_until(lambda: "dispatch" in world.events)

    def lost() -> bool:
        world.leases.renewal = lambda: True
        if failure:
            raise ConnectionError("the database is away")
        return False

    with capture_logs() as logs:
        world.leases.renewal = lost
        await poll_until(lambda: world.events.count("acquire") == 2)
    assert "scheduled_task_lease_lost" in [log["event"] for log in logs]
    lost_at = world.events.index("release")
    assert world.events[lost_at - 1] == "rest"
    assert world.events[lost_at + 1 : lost_at + 3] == ["acquire", "repair"]


async def test_cancelling_a_release_does_not_leave_the_lease_held(world):
    """A stopping process ends its lease although it is in a hurry."""
    releasing, finish = asyncio.Event(), asyncio.Event()

    async def slowly() -> None:
        releasing.set()
        await finish.wait()

    world.leases.before_release = slowly
    await world.scheduler.start()
    await poll_until(lambda: "dispatch" in world.events)
    drain = asyncio.create_task(world.scheduler.drain())
    await asyncio.wait_for(releasing.wait(), 1)
    drain.cancel()
    await asyncio.sleep(0)
    finish.set()
    await poll_until(lambda: world.leases.free)


async def test_a_scheduler_that_waits_for_the_lease_can_always_be_stopped(world):
    """It gives a lease back it did not get: a stop in between is not forgotten."""
    releasing, finish = asyncio.Event(), asyncio.Event()

    async def slowly() -> None:
        releasing.set()
        await finish.wait()

    world.leases.free = False
    world.leases.before_release = slowly
    await world.scheduler.start()
    await asyncio.wait_for(releasing.wait(), 1)
    drain = asyncio.create_task(world.scheduler.drain())
    await asyncio.sleep(0.01)
    finish.set()
    ended, _ = await asyncio.wait({drain}, timeout=0.5)
    assert ended
    world.leases.free = True
    await asyncio.sleep(0.03)
    assert world.events == []


async def _drain_during(world: World, ending: asyncio.Event, end: asyncio.Event):
    """Lose the lease and drain the scheduler while *ending* its work takes time."""
    world.leases.renewal = lambda: False
    await asyncio.wait_for(ending.wait(), 1)
    drain = asyncio.create_task(world.scheduler.drain())
    done, _ = await asyncio.wait({drain}, timeout=0.02)
    assert not done
    assert not world.leases.free  # Nobody else may repair yet.
    end.set()
    done, _ = await asyncio.wait({drain}, timeout=1)
    assert done
    assert world.leases.free


async def test_a_scheduler_that_ends_its_repair_can_be_stopped(world, monkeypatch):
    """A worker that lost its lease because it stood still is replaced, too."""
    ending, end = asyncio.Event(), asyncio.Event()

    async def repair(*, sweep: bool) -> None:
        del sweep
        world.events.append("repair")
        try:
            await asyncio.Event().wait()
        finally:
            ending.set()
            await end.wait()

    monkeypatch.setattr(recovery_worker, "FIRST_PASS_SECONDS", 0.01)
    worker = HarnessRecoveryWorker(AsyncMock(), Mock())
    monkeypatch.setattr(worker, "repair", repair)
    world.scheduler.repair = worker
    await world.scheduler.start()
    await world.seen("dispatch")
    await _drain_during(world, ending, end)
    await asyncio.sleep(0.03)
    assert world.events.count("acquire") == 1


async def test_a_scheduler_that_ends_its_dispatch_ends_its_repair_too(world):
    ending, end = asyncio.Event(), asyncio.Event()

    async def reconcile() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ending.set()
            await end.wait()

    world.launcher.reconcile_runs = reconcile
    await world.scheduler.start()
    await world.seen("recover")
    await _drain_during(world, ending, end)
    assert world.events[-2:] == ["rest", "release"]


async def test_a_failing_iteration_does_not_end_the_scheduler(world):
    world.fail_recovery = True
    message = HarnessScheduledMessage()
    with capture_logs() as logs:
        await world.scheduler.start()
        await poll_until(lambda: world.events.count("recover") >= 2)
        assert "dispatch" not in world.events
        # Chat messages do not wait for the tasks.
        world.messages.due = [message]
        await poll_until(lambda: world.messages.delivered == [message])
        world.fail_recovery = False
        await poll_until(lambda: "dispatch" in world.events)
    assert "scheduled_task_scheduler_iteration_failed" in [log["event"] for log in logs]


async def test_launches_beyond_the_capacity_are_skipped(world):
    world.launcher.due = MAX_LAUNCHES + 1
    await world.scheduler.start()
    await poll_until(lambda: world.store.updates)
    assert world.launcher.launched == MAX_LAUNCHES
    assert [update["reason"] for update in world.store.updates] == [
        "scheduler_at_capacity"
    ]
