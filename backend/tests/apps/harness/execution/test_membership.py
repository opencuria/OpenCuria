"""A worker's presence: beats, its place among the others, who counts as dead."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError
from django.utils import timezone
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.contracts.workers import WorkerIdentity
from apps.harness.execution.membership import (
    MembershipTiming,
    StaleObserver,
    WorkerMembership,
)
from apps.harness.models.commands import HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from tests.apps.harness.execution.commands_fixtures import (
    FAST,
    move,
    present,
    running,
)
from tests.apps.harness.support.helpers import create_session, poll_until


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Driven:
    """The runs of this process; notes the ones it lost."""

    def __init__(self) -> None:
        self.runs: dict[uuid.UUID, uuid.UUID] = {}
        self.lost: set[uuid.UUID] = set()
        #: How often the runs that a write found lost were looked for.
        self.ended = 0

    def owned(self) -> Mapping[uuid.UUID, uuid.UUID]:
        return dict(self.runs)

    def lose(self, run_ids) -> None:
        self.lost.update(run_ids)

    def end_lost(self) -> None:
        self.ended += 1


def _membership(
    clock: Clock | None = None, *, release: str = "mine", runs: Driven | None = None
) -> WorkerMembership:
    return WorkerMembership(
        WorkerIdentity(uuid.uuid4(), release=release),
        runs or Driven(),
        timing=MembershipTiming(beat=3600, standby_beat=3600),
        clock=clock or Clock(),
    )


async def _look(
    membership: WorkerMembership, clock: Clock, *, seconds: float, step: float = 5
) -> None:
    """Let the membership beat every *step* seconds for *seconds*."""
    elapsed = 0.0
    while elapsed < seconds:
        clock.now += step
        elapsed += step
        await membership.tick()


def test_only_what_stays_stale_under_observation_is_confirmed():
    clock = Clock()
    observer = StaleObserver(seconds=60, max_gap=15, clock=clock)
    assert observer.observe({"a"}) == set()
    for _ in range(5):
        clock.now += 10
        assert observer.observe({"a", "b"}) == set()
    clock.now += 10
    assert observer.observe({"a", "b"}) == {"a"}
    clock.now += 1
    # One look without it, and it starts over.
    assert observer.observe({"b"}) == set()
    assert observer.observe({"a"}) == set()


@pytest.mark.parametrize("interruption", ["gap", "reset"])
def test_a_time_without_looking_proves_nothing(interruption):
    """The observer slept or the database was away: everybody looked stale."""
    clock = Clock()
    observer = StaleObserver(seconds=60, max_gap=15, clock=clock)
    observer.observe({"a"})
    if interruption == "gap":
        clock.now += 3600
    else:
        clock.now += 10
        observer.reset()
    assert observer.observe({"a"}) == set()
    for _ in range(5):
        clock.now += 10
        assert observer.observe({"a"}) == set()
    clock.now += 10
    assert observer.observe({"a"}) == {"a"}


@pytest.mark.django_db(transaction=True)
async def test_an_active_worker_silent_for_long_enough_is_replaced():
    clock = Clock()
    silent = uuid.uuid4()
    await sync_to_async(Workers.join)(WorkerIdentity(silent, release="other"))
    await HarnessExecutionHeartbeat.objects.aupdate(
        beat_at=timezone.now() - timedelta(seconds=31)
    )
    membership = _membership(clock)
    await HarnessExecutionHeartbeat.objects.acreate(
        owner_id=membership.owner_id,
        beat_at=timezone.now(),
        started_at=timezone.now(),
        state="standby",
        release="mine",
    )
    await _look(membership, clock, seconds=60)
    assert membership.state == "standby"
    assert not membership.dead
    await _look(membership, clock, seconds=5)
    assert membership.dead == {silent}
    assert membership.state == "active"
    assert membership.leads
    # Its release comes back and does not take the work away again.
    returned = await sync_to_async(Workers.join)(
        WorkerIdentity(uuid.uuid4(), release="other")
    )
    assert returned == "standby"


@pytest.mark.django_db(transaction=True)
async def test_a_worker_whose_clock_is_wrong_is_not_dead():
    """Its beat looks old here, but it moves."""
    clock = Clock()
    owner = await sync_to_async(present)(age=600)
    membership = _membership(clock)
    await HarnessExecutionHeartbeat.objects.acreate(
        owner_id=membership.owner_id,
        beat_at=timezone.now(),
        started_at=timezone.now(),
        state="standby",
    )
    for _ in range(30):
        clock.now += 5
        await HarnessExecutionHeartbeat.objects.filter(owner_id=owner).aupdate(
            beat_at=timezone.now() - timedelta(seconds=600)
        )
        await membership.tick()
    assert not membership.dead
    assert membership.state == "standby"


@pytest.mark.django_db(transaction=True)
async def test_a_database_outage_makes_nobody_dead(monkeypatch):
    """All beats failed alike: the time does not count for anybody."""
    clock = Clock()
    membership = _membership(clock)
    membership._timing = MembershipTiming(beat=FAST, standby_beat=FAST)
    await sync_to_async(present)(age=31, state="draining")
    await membership.start()
    failing = False
    beat = Workers.beat

    def flaky(worker: WorkerIdentity) -> bool:
        if failing:
            raise OperationalError("server closed the connection unexpectedly")
        return beat(worker)

    monkeypatch.setattr(Workers, "beat", staticmethod(flaky))
    with capture_logs() as logs:
        try:
            for _ in range(5):
                clock.now += 10
                await _ticked(membership)
            failing = True
            await poll_until(
                lambda: any("heartbeat_failed" in log["event"] for log in logs)
            )
            failing = False
            clock.now += 10
            await _ticked(membership)
            await _ticked(membership)
            assert not membership.dead
            assert membership.state == "active"
        finally:
            await membership.stop()


async def _ticked(membership: WorkerMembership) -> None:
    """Wait until the presence loop looked at the workers at this time."""
    now = membership._clock()
    await poll_until(lambda: membership._ticked_at == now)
    async with membership._turn:
        pass


@pytest.mark.django_db(transaction=True)
async def test_the_state_a_newer_worker_gives_reaches_this_one():
    membership = _membership()
    await membership.start()
    try:
        assert membership.leads
        await sync_to_async(Workers.join)(WorkerIdentity(uuid.uuid4(), release="next"))
        await asyncio.wait_for(membership.changed.wait(5), 3)
        assert membership.state == "draining"
        assert not membership.leads
    finally:
        await membership.stop()


@pytest.mark.django_db(transaction=True)
async def test_a_pause_stops_leading_and_ends_by_itself():
    membership = _membership()
    await membership.start()
    try:
        await sync_to_async(Workers.pause)(0.3)
        await membership.tick()
        assert membership.paused
        assert not membership.leads
        await asyncio.sleep(0.35)
        await membership.tick()
        assert membership.leads
    finally:
        await membership.stop()


@pytest.mark.django_db(transaction=True)
async def test_runs_are_renewed_at_their_own_pace_and_lost_ones_let_go(
    harness_workspace,
):
    clock, driven = Clock(), Driven()
    membership = _membership(clock, runs=driven)
    await membership.start()
    try:
        sessions = [
            await sync_to_async(create_session)(harness_workspace) for _ in range(2)
        ]
        rows = [
            await sync_to_async(running)(session, membership.owner_id)
            for session in sessions
        ]
        driven.runs = {row.id: row.owner_token for row in rows}
        past = timezone.now() - timedelta(minutes=3)
        await HarnessRun.objects.aupdate(heartbeat_at=past)
        await membership.tick()
        await HarnessRun.objects.aupdate(heartbeat_at=past)
        clock.now += 5
        await membership.tick()
        # Renewed with the first beat, not with every one.
        assert await HarnessRun.objects.filter(heartbeat_at=past).acount() == 2
        await sync_to_async(move)(rows[0], await sync_to_async(present)(state="active"))
        clock.now += 30
        looked = driven.ended
        await membership.tick()
        assert driven.lost == {rows[0].id}
        # And those a refused write found lost already.
        assert driven.ended == looked + 1
        await rows[1].arefresh_from_db()
        assert rows[1].heartbeat_at > past
    finally:
        await membership.stop()


@pytest.mark.django_db(transaction=True)
async def test_a_worker_that_was_given_up_comes_back_only_to_end(monkeypatch):
    membership = _membership()
    await membership.start()
    follow = membership._follow
    leading: list[bool] = []

    async def note(*args: Any) -> None:
        leading.append(membership.leads)
        await follow(*args)

    monkeypatch.setattr(membership, "_follow", note)
    try:
        other = await sync_to_async(present)(release="next")
        await HarnessExecutionHeartbeat.objects.filter(
            owner_id=membership.owner_id
        ).adelete()
        await membership.tick()
        assert membership.state == "draining"
        # Not even until it read what the others are.
        assert leading == [False]
        assert membership.take_was_dead()
        assert not membership.take_was_dead()
        active = await HarnessExecutionHeartbeat.objects.aget(state="active")
        assert active.owner_id == other
    finally:
        await membership.stop()


@pytest.mark.django_db(transaction=True)
async def test_the_last_worker_left_serves_again():
    """The new release stopped in order while the old one still drains."""
    membership = _membership()
    await membership.start()
    try:
        new = await sync_to_async(present)(state="standby", release="next")
        await sync_to_async(Workers.activate)("next")
        await membership.tick()
        assert membership.state == "draining"
        await sync_to_async(Workers.leave)(new)
        await membership.tick()
        assert membership.state == "active"
        # It is told apart from a dead one: the new release gets its work back.
        joined = await sync_to_async(Workers.join)(
            WorkerIdentity(uuid.uuid4(), release="next")
        )
        assert joined == "active"
    finally:
        await membership.stop()


@pytest.mark.django_db(transaction=True)
async def test_a_stopping_worker_never_becomes_active_again():
    membership = _membership()
    await membership.start()
    try:
        await membership.drain()
        await membership.tick()
        assert membership.state == "draining"
        await sync_to_async(Workers.activate)("mine")
        await membership.tick()
        assert membership.state == "draining"
        row = await HarnessExecutionHeartbeat.objects.aget(owner_id=membership.owner_id)
        assert row.state == "draining"
    finally:
        await membership.stop()
    assert not await HarnessExecutionHeartbeat.objects.aexists()


@pytest.mark.django_db(transaction=True)
async def test_no_beat_brings_a_worker_back_that_left():
    membership = _membership()
    membership._timing = MembershipTiming(beat=0, standby_beat=0)
    await membership.start()
    await membership.drain()
    await asyncio.sleep(0.05)
    assert await membership.leave_drained()
    await asyncio.sleep(0.05)
    assert not await HarnessExecutionHeartbeat.objects.aexists()


@pytest.mark.django_db(transaction=True)
async def test_leaving_an_unreachable_database_does_not_hold_the_process(monkeypatch):
    class Unreachable(Workers):
        @staticmethod
        @override
        def leave(owner_id: uuid.UUID) -> None:
            raise OperationalError("connection refused")

        @staticmethod
        @override
        def drain(owner_id: uuid.UUID) -> None:
            raise OperationalError("connection refused")

    membership = _membership()
    await membership.start()
    membership.repository = Unreachable
    with capture_logs() as logs:
        await membership.drain()
        await asyncio.wait_for(membership.stop(), 3)
    assert [log["event"] for log in logs if log["log_level"] == "error"] == [
        "harness_execution_worker_drain_failed",
        "harness_execution_worker_leave_failed",
    ]
    assert membership._task is None


@pytest.mark.django_db(transaction=True)
async def test_dead_workers_are_announced_although_disconnecting_them_fails():
    clock = Clock()
    dead = await sync_to_async(present)(age=31, state="draining")
    membership = _membership(clock)

    class NotAllowed(Workers):
        @staticmethod
        @override
        def disconnect(owner_ids) -> None:
            raise OperationalError("must be a member of the role")

    await membership.start()
    membership.repository = NotAllowed
    try:
        with capture_logs() as logs:
            await _look(membership, clock, seconds=70)
        assert membership.dead == {dead}
        assert "harness_execution_disconnect_failed" in [log["event"] for log in logs]
        await asyncio.wait_for(membership.died.wait(5), 1)
        await sync_to_async(Workers.give_up)([dead])
        await membership.tick()
        assert not membership.dead
    finally:
        await membership.stop()
