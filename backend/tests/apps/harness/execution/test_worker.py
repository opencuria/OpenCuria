"""One execution worker's life: join, serve, drain, end, whatever fails."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError
from structlog.testing import capture_logs

from apps.harness.contracts.workers import WorkerIdentity
from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.execution.handover import RunHandover
from apps.harness.execution.membership import MembershipTiming
from apps.harness.execution.worker import ExecutionWorker, SupervisedJobs
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import HarnessCommand, HarnessExecutionHeartbeat
from apps.harness.plugin_setup import PluginSetupWorker
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from apps.harness.services import HarnessService
from apps.notifications.services.worker import NotificationWorker
from common.exceptions import ConflictError
from tests.apps.harness.execution.commands_fixtures import (
    drainable_double,
    failure_code,
    fast_settings,
    idle_jobs,
    job_double,
    launching_double,
    local_runs_double,
    present,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import poll_until

pytestmark = pytest.mark.django_db(transaction=True)


def _recorded_jobs(events: list[str]) -> SupervisedJobs:
    """Jobs that note every step of their lives."""
    jobs = SupervisedJobs(
        scheduler=launching_double(),
        notifications=job_double(),
        plugin_setups=drainable_double(),
    )
    for name in ("scheduler", "notifications", "plugin_setups"):
        job = getattr(jobs, name)
        for step in ("start", "drain", "stop"):
            if hasattr(job, step):
                getattr(job, step).side_effect = lambda note=f"{name}.{step}": (
                    events.append(note)
                )
    return jobs


def _recording_settings(events: list[str], **changes: float):
    settings = fast_settings(**changes)
    for name in ("start_transport", "stop_transport"):
        hook = getattr(settings, name)
        hook.side_effect = lambda note=name: events.append(note)
    return settings


async def _state(worker: ExecutionWorker) -> str | None:
    row = await HarnessExecutionHeartbeat.objects.filter(
        owner_id=worker.owner_id
    ).afirst()
    return row.state if row else None


async def _reach(worker: ExecutionWorker, *, leading: bool) -> None:
    await poll_until(lambda: worker._leading is leading)


async def test_the_active_worker_prepares_first_and_releases_everything_last():
    events: list[str] = []
    service = service_double(
        shutdown_runs=AsyncMock(side_effect=lambda: events.append("shutdown_runs"))
    )
    worker = worker_for(
        service, jobs=_recorded_jobs(events), settings=_recording_settings(events)
    )
    await worker.start()
    await worker.start()
    try:
        await _reach(worker, leading=True)
        assert events == [
            "start_transport",
            "notifications.start",
            "plugin_setups.start",
            "scheduler.start",
        ]
        assert await _state(worker) == "active"
        assert service.run_service_for_engine().worker_id == worker.owner_id
    finally:
        await worker.stop()
    assert events[4:] == [
        "scheduler.drain",
        "notifications.stop",
        "plugin_setups.stop",
        "scheduler.stop",
        "shutdown_runs",
        "stop_transport",
    ]
    assert await _state(worker) is None
    await worker.stop()
    assert events[-1] == "stop_transport"
    assert events.count("stop_transport") == 1


async def test_a_worker_that_cannot_prepare_never_replaces_the_active_one():
    """Joining comes last: a broken release changes nothing."""
    active = await sync_to_async(present)()
    settings = fast_settings()
    assert isinstance(settings.start_transport, AsyncMock)
    settings.start_transport.side_effect = ConnectionError("redis is away")
    worker = worker_for(service_double(), settings=settings)
    with pytest.raises(ConnectionError):
        await worker.start()
    assert await _state(worker) is None
    row = await HarnessExecutionHeartbeat.objects.aget(owner_id=active)
    assert row.state == "active"
    assert isinstance(settings.stop_transport, AsyncMock)
    settings.stop_transport.assert_awaited_once()


async def test_a_replaced_worker_hands_the_jobs_on_and_ends_by_itself():
    events: list[str] = []
    old = worker_for(service_double(), jobs=_recorded_jobs(events), release="r1")
    new = worker_for(service_double(), release="r2")
    await old.start()
    await _reach(old, leading=True)
    del events[:]
    await new.start()
    try:
        await asyncio.wait_for(old.wait_drained(), 5)
        assert events == [
            "scheduler.drain",
            "plugin_setups.drain",
            "notifications.stop",
        ]
        assert await _state(old) is None
        assert await _state(new) == "active"
        await _reach(new, leading=True)
    finally:
        await old.stop()
        await new.stop()


@pytest.mark.parametrize(
    "holder", ["lane", "scheduler", "plugin_setups", "local_runs", "background"]
)
async def test_a_replaced_worker_stays_until_nothing_is_left(holder, monkeypatch):
    """Runs, launches, setups, requests and detached work each keep it alive."""
    service = service_double()
    jobs = SupervisedJobs(
        scheduler=launching_double(),
        notifications=job_double(),
        plugin_setups=drainable_double(),
    )
    worker = worker_for(service, jobs=jobs)
    if holder == "lane":
        held = Mock(busy=True, start=Mock(), look=Mock(), stop=AsyncMock())
        monkeypatch.setattr(worker, "lane", held)
    else:
        held = getattr(service, holder, None) or getattr(jobs, holder)
        held.busy = True
    await worker.start()
    try:
        await _reach(worker, leading=True)
        await sync_to_async(present)(state="standby", release="next")
        await sync_to_async(Workers.activate)("next")
        await _reach(worker, leading=False)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(worker.wait_drained(), 0.1)
        assert await _state(worker) == "draining"
        held.busy = False
        await asyncio.wait_for(worker.wait_drained(), 5)
        assert await _state(worker) is None
    finally:
        await worker.stop()


@pytest.mark.parametrize("name", ["lane", "plugin_setups", "notifications"])
async def test_a_stop_while_a_job_still_ends_is_not_forgotten(name, monkeypatch):
    """The process stops while its worker hands the jobs on."""
    ending, end = asyncio.Event(), asyncio.Event()

    async def loop(*_args: object) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            ending.set()
            await end.wait()

    jobs = SupervisedJobs(
        scheduler=launching_double(),
        notifications=NotificationWorker(proxy=AsyncMock()),
        plugin_setups=PluginSetupWorker(runtime=Mock()),
    )
    worker = worker_for(service_double(), jobs=jobs)
    monkeypatch.setattr(PluginSetupWorker, "_loop", loop)
    monkeypatch.setattr(NotificationWorker, "_run", loop)
    monkeypatch.setattr(worker.lane, "_run", loop)
    slow = getattr(worker, name)
    for other in {worker.lane, *vars(jobs).values()} - {slow}:
        monkeypatch.setattr(other, "stop", AsyncMock())
        if hasattr(other, "drain"):
            monkeypatch.setattr(other, "drain", AsyncMock())
    await worker.start()
    await _reach(worker, leading=True)
    await sync_to_async(present)(release="next")
    await HarnessExecutionHeartbeat.objects.filter(owner_id=worker.owner_id).aupdate(
        state="standby"
    )
    await asyncio.wait_for(ending.wait(), 3)
    stop = asyncio.create_task(worker.stop())
    done, _ = await asyncio.wait({stop}, timeout=0.05)
    assert not done
    end.set()
    done, _ = await asyncio.wait({stop}, timeout=5)
    assert done
    assert await _state(worker) is None


async def test_a_draining_worker_that_is_activated_again_goes_on(monkeypatch):
    """The installer's rollback while the old worker still has runs."""
    service = service_double(local_runs=local_runs_double(busy=True))
    events: list[str] = []
    worker = worker_for(service, jobs=_recorded_jobs(events), release="old")
    await worker.start()
    try:
        await _reach(worker, leading=True)
        await sync_to_async(present)(state="standby", release="new")
        await sync_to_async(Workers.activate)("new")
        await _reach(worker, leading=False)
        await sync_to_async(Workers.activate)("old")
        await _reach(worker, leading=True)
        assert events[-3:] == [
            "notifications.start",
            "plugin_setups.start",
            "scheduler.start",
        ]
    finally:
        await worker.stop()


async def test_a_worker_standing_by_serves_nothing_until_the_active_one_left():
    active = worker_for(service_double(), release="new")
    standby = worker_for(service_double(), release="old")
    await sync_to_async(Workers.join)(WorkerIdentity(uuid.uuid4(), release="old"))
    await active.start()
    await standby.start()
    start = AsyncMock(side_effect=ValueError("answered"))
    standby.lane.dispatcher.execute = start
    try:
        assert await _state(standby) == "standby"
        await _reach(active, leading=True)
        await asyncio.sleep(0.05)
        assert not standby._leading
        assert not standby.lane.busy
        await active.stop()
        await _reach(standby, leading=True)
        assert await _state(standby) == "active"
        with pytest.raises(ValueError, match="answered"):
            await asyncio.wait_for(
                HarnessCommandClient(interval=0.005).call("start", {"prompt": "x"}), 3
            )
    finally:
        await active.stop()
        await standby.stop()


def _handover() -> tuple[Mock, list[object]]:
    """A handover that notes what it is asked for."""
    asked: list[object] = []
    handover = Mock(spec=RunHandover)
    handover.request.side_effect = lambda *, delay: asked.append(delay)
    handover.withdraw.side_effect = lambda: asked.append(None)
    handover.join = AsyncMock()
    return handover, asked


async def test_runs_are_asked_to_leave_while_replaced_or_paused():
    service = service_double(local_runs=local_runs_double(busy=True))
    handover, asked = _handover()
    worker = worker_for(
        service, handover=handover, settings=fast_settings(handover_after=600)
    )
    await worker.start()
    try:
        await _reach(worker, leading=True)
        assert asked == []
        await sync_to_async(Workers.pause)(60)
        await poll_until(lambda: asked == [0])
        await sync_to_async(Workers.resume)()
        await poll_until(lambda: asked == [0, None])
        await sync_to_async(present)(state="standby", release="next")
        await sync_to_async(Workers.activate)("next")
        await poll_until(lambda: asked == [0, None, 600])
        handover.join.assert_not_awaited()
    finally:
        await worker.stop()
    assert asked == [0, None, 600, 0]
    handover.join.assert_awaited_once()


async def test_a_stop_gives_the_runs_time_to_move_but_not_for_ever():
    """The runs that do not move in time are ended; nothing waits longer."""
    order: list[str] = []
    handover, _asked = _handover()

    async def join() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            order.append("gave up moving")

    handover.join = AsyncMock(side_effect=join)
    service = service_double(
        shutdown_runs=AsyncMock(side_effect=lambda: order.append("shutdown_runs"))
    )
    worker = worker_for(
        service,
        handover=handover,
        settings=fast_settings(stop_handover_seconds=0.05),
    )
    await worker.start()
    await asyncio.wait_for(worker.stop(), 5)
    assert order == ["gave up moving", "shutdown_runs"]
    assert await _state(worker) is None


async def test_a_stop_lets_a_launch_and_its_start_finish_before_the_runs_move():
    """The start of a scheduled run is not lost because its worker stops."""
    order: list[str] = []
    draining, entered = asyncio.Event(), asyncio.Event()
    requested, begun = asyncio.Event(), asyncio.Event()

    async def execute(kind: str, payload: JsonObject) -> str:
        del payload
        entered.set()
        await begun.wait()
        order.append(kind)
        return "message"

    handover, _asked = _handover()
    handover.join = AsyncMock(side_effect=lambda: order.append("join"))
    scheduler = launching_double()
    scheduler.drain.side_effect = draining.set
    scheduler.finish_launches.side_effect = requested.wait
    scheduler.stop.side_effect = lambda: order.append("scheduler.stop")
    worker = worker_for(
        service_double(),
        jobs=replace(idle_jobs(), scheduler=scheduler),
        handover=handover,
        settings=fast_settings(stop_handover_seconds=5),
    )
    worker.lane.dispatcher.execute = execute
    await worker.start()
    await _reach(worker, leading=True)
    stopping = asyncio.create_task(worker.stop())
    await asyncio.wait_for(draining.wait(), 3)
    # The launch asks for its run only now; no other worker is there to take it.
    asked = asyncio.create_task(
        HarnessCommandClient(interval=0.005).call("start", {"prompt": "x"})
    )
    await asyncio.wait_for(entered.wait(), 3)
    assert await _state(worker) == "active"
    requested.set()
    await poll_until(lambda: "scheduler.stop" in order)
    assert "join" not in order
    begun.set()
    assert await asyncio.wait_for(asked, 3) == "message"
    await asyncio.wait_for(stopping, 5)
    assert order == ["scheduler.stop", "start", "join"]
    assert await _state(worker) is None


async def test_a_stop_leaves_what_waited_for_a_moved_run_to_the_next_worker():
    """Neither the user's stop nor a message ends with the worker that stops."""
    moved = asyncio.Event()

    async def execute(kind: str, payload: JsonObject) -> None:
        del kind, payload
        await moved.wait()
        raise ConflictError("The run left")

    handover, _asked = _handover()
    handover.join = AsyncMock(side_effect=moved.set)
    worker = worker_for(
        service_double(),
        handover=handover,
        settings=fast_settings(stop_handover_seconds=5),
    )
    worker.lane.dispatcher.execute = execute
    await worker.start()
    await _reach(worker, leading=True)
    stop = await sync_to_async(Commands.enqueue)(
        "abort", {"session_id": str(uuid.uuid4())}
    )
    await poll_until(lambda: worker.lane.busy)
    await asyncio.wait_for(worker.stop(), 5)
    row = await sync_to_async(Commands.get)(stop.id)
    assert (row.state, row.owner_id) == ("queued", None)


async def test_a_stop_does_not_wait_for_a_launch_for_ever():
    scheduler = launching_double()
    scheduler.finish_launches.side_effect = asyncio.Event().wait
    worker = worker_for(
        service_double(),
        jobs=replace(idle_jobs(), scheduler=scheduler),
        settings=fast_settings(stop_launch_seconds=0.05),
    )
    await worker.start()
    await _reach(worker, leading=True)
    await asyncio.wait_for(worker.stop(), 5)
    scheduler.stop.assert_awaited_once()
    assert await _state(worker) is None


@pytest.mark.parametrize("failure", ["hangs", "raises"])
async def test_a_stop_is_bounded_and_always_leaves_the_workers(failure):
    """A worker that is gone from the table is recovered from at once."""

    async def shutdown_runs() -> None:
        if failure == "raises":
            raise RuntimeError("engine is stuck")
        await asyncio.Event().wait()

    settings = fast_settings(stop_seconds=0.2)
    worker = worker_for(service_double(shutdown_runs=shutdown_runs), settings=settings)
    await worker.start()
    with capture_logs() as logs:
        await asyncio.wait_for(worker.stop(), 5)
    expected = "timed_out" if failure == "hangs" else "step_failed"
    assert f"harness_execution_stop_{expected}" in [log["event"] for log in logs]
    assert await _state(worker) is None
    assert isinstance(settings.stop_transport, AsyncMock)
    settings.stop_transport.assert_awaited_once()


async def test_a_stop_without_the_database_gives_up_early(monkeypatch):
    """The host goes down: database, Redis and runners are gone already."""

    def refuse(*args: object) -> None:
        raise OperationalError("could not connect to server")

    worker = worker_for(
        service_double(shutdown_runs=asyncio.Event().wait),
        settings=fast_settings(stop_seconds=60, stop_cut_off_seconds=0.3),
        timing=MembershipTiming(beat=0.02),
    )
    await worker.start()
    # It answers a while longer: until then the stop has its time.
    stopping = asyncio.create_task(worker.stop())
    await asyncio.sleep(0.5)
    assert not stopping.done()
    for name in ("beat", "leave"):
        monkeypatch.setattr(Workers, name, refuse)
    with capture_logs() as logs:
        await asyncio.wait_for(stopping, 5)
    assert "harness_execution_stop_timed_out" in [log["event"] for log in logs]


async def test_a_step_of_the_stop_that_fails_keeps_no_other_from_ending():
    ended: list[str] = []
    jobs = _recorded_jobs(ended)
    assert isinstance(jobs.notifications, AsyncMock)
    jobs.notifications.stop.side_effect = RuntimeError("relay is stuck")
    handover, _asked = _handover()
    handover.join.side_effect = RuntimeError("nobody adopts")
    service = service_double(
        shutdown_runs=AsyncMock(side_effect=lambda: ended.append("shutdown_runs"))
    )
    worker = worker_for(service, jobs=jobs, handover=handover)
    await worker.start()
    await asyncio.wait_for(worker.stop(), 5)
    assert ended[-3:] == ["plugin_setups.stop", "scheduler.stop", "shutdown_runs"]
    assert await _state(worker) is None


async def test_a_job_that_does_not_start_is_repeated_and_requests_are_served():
    jobs = SupervisedJobs(
        scheduler=launching_double(),
        notifications=job_double(),
        plugin_setups=drainable_double(),
    )
    notifications = jobs.notifications
    assert isinstance(notifications, AsyncMock)
    notifications.start.side_effect = [RuntimeError("no relay"), None]
    worker = worker_for(service_double(), jobs=jobs)
    with capture_logs() as logs:
        await worker.start()
        try:
            await _reach(worker, leading=True)
        finally:
            await worker.stop()
    assert "harness_execution_worker_step_failed" in [log["event"] for log in logs]
    assert notifications.start.await_count == 2


async def test_a_worker_given_up_while_it_stood_still_ends_what_it_began():
    """Somebody else settled its requests and launches: it only ends."""
    entered = asyncio.Event()

    async def execute(kind: str, payload: JsonObject) -> None:
        del kind, payload
        entered.set()
        await asyncio.Event().wait()

    events: list[str] = []
    worker = worker_for(service_double(), jobs=_recorded_jobs(events))
    worker.lane.dispatcher.execute = execute
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    await worker.start()
    try:
        await asyncio.wait_for(entered.wait(), 3)
        await _reach(worker, leading=True)
        del events[:]
        await sync_to_async(present)(release="next")
        await HarnessExecutionHeartbeat.objects.filter(
            owner_id=worker.owner_id
        ).adelete()
        await asyncio.wait_for(worker.wait_drained(), 5)
        assert events == [
            "scheduler.drain",
            "plugin_setups.drain",
            "notifications.stop",
            "scheduler.stop",
        ]
    finally:
        await worker.stop()
    row = await sync_to_async(Commands.get)(queued.id)
    assert row.state == HarnessCommand.State.COMPLETED
    assert failure_code(row) == "execution_interrupted"
    assert await _state(worker) is None


async def test_a_worker_given_up_and_needed_again_starts_its_jobs_anew():
    """It stood still, its successor died: it leads again with fresh jobs."""
    events: list[str] = []
    worker = worker_for(service_double(), jobs=_recorded_jobs(events))
    await worker.start()
    try:
        await _reach(worker, leading=True)
        del events[:]
        await HarnessExecutionHeartbeat.objects.filter(
            owner_id=worker.owner_id
        ).adelete()
        await poll_until(lambda: events[-1:] == ["scheduler.start"])
        assert events.index("scheduler.stop") < events.index("notifications.start")
        assert await _state(worker) == "active"
    finally:
        await worker.stop()


async def test_the_live_service_creates_runs_for_its_worker():
    service = HarnessService()
    worker = worker_for(service)
    assert service.run_service_for_engine().worker_id == worker.owner_id
