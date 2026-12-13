"""Tests for the execution worker: ownership, startup, polling, replies and shutdown."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Collection
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.contracts.commands import CommandResult
from apps.harness.execution.commands import (
    HarnessCommandClient,
)
from apps.harness.execution.worker import SupervisedJobs, WorkerSettings
from apps.harness.models.commands import (
    ADMISSION_COMMAND_KINDS,
    CONTROL_COMMAND_KINDS,
    HarnessCommand,
    HarnessExecutionHeartbeat,
)
from apps.harness.repositories.commands import ExecutionHeartbeatRepository
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from common.exceptions import NotFoundError
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    expire_presence,
    failure_code,
    job_double,
    scheduler_double,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import poll_until


@pytest.mark.django_db(transaction=True)
async def test_worker_handles_control_while_admission_waits_and_shutdown_settles(
    execution_guards,
):
    entered = asyncio.Event()
    gate = asyncio.Event()
    session_id = uuid.uuid4()

    async def start_run(*args, **kwargs):
        entered.set()
        await gate.wait()
        return SimpleNamespace(id=uuid.uuid4())

    service = service_double(
        conversations=SimpleNamespace(
            get_session=Mock(return_value=SimpleNamespace(id=session_id))
        ),
        start_run=AsyncMock(side_effect=start_run),
        abort_run=AsyncMock(return_value=SimpleNamespace(id=session_id)),
        run_registry=SimpleNamespace(records={}),
    )
    worker = worker_for(service, execution_guards)
    await worker.start()
    start = await sync_to_async(Commands.enqueue)(
        "start", {"session_id": str(session_id), "prompt": "hello"}
    )
    try:
        await asyncio.wait_for(entered.wait(), 3)
        client = HarnessCommandClient(interval=0.001)
        assert await asyncio.wait_for(
            client.call("abort", {"session_id": str(session_id)}), 3
        ) == str(session_id)
        await asyncio.wait_for(worker.stop(), 3)
        completed = await sync_to_async(Commands.get)(start.id)
        assert completed.state == HarnessCommand.State.COMPLETED
        assert failure_code(completed) == "execution_interrupted"
    finally:
        gate.set()
        await worker.stop()


async def test_worker_cannot_recover_while_another_execution_owner_lives(
    execution_guards,
):
    execution_guards().acquire()
    scheduler, recovery, start_transport = scheduler_double(), job_double(), AsyncMock()
    worker = worker_for(
        service_double(),
        execution_guards,
        jobs=SupervisedJobs(
            scheduler=scheduler, notifications=job_double(), recovery=recovery
        ),
        settings=WorkerSettings(
            start_transport=start_transport, stop_transport=AsyncMock()
        ),
    )
    with pytest.raises(RuntimeError, match="one execution worker"):
        await worker.start()
    recovery.start.assert_not_awaited()
    scheduler.start.assert_not_awaited()
    start_transport.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
async def test_preentry_command_cancellation_is_completed_by_supervisor(
    execution_guards,
):
    service = service_double(run_registry=SimpleNamespace(records={}))
    worker = worker_for(service, execution_guards)
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(worker.owner_id)
    entered = False

    async def never_entered():
        nonlocal entered
        entered = True

    task = asyncio.create_task(never_entered())
    worker._commands[task] = claimed
    await worker.stop()
    result = await sync_to_async(Commands.get)(queued.id)
    assert not entered
    assert result.state == HarnessCommand.State.COMPLETED
    assert failure_code(result) == "execution_interrupted"


@pytest.mark.django_db(transaction=True)
async def test_result_storage_failure_retries_reply_without_repeating_effect(
    execution_guards,
):
    from django.db import OperationalError

    calls = 0

    class Storage(Commands):
        @staticmethod
        @override
        def complete(
            command_id: uuid.UUID, owner_id: uuid.UUID, result: CommandResult
        ) -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("temporary storage outage")
            return Commands.complete(command_id, owner_id, result)

    service = service_double(run_registry=SimpleNamespace(records={}))
    worker = worker_for(service, execution_guards)
    worker.repository = Storage
    execute = AsyncMock(return_value="already performed")
    worker.dispatcher.execute = execute
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(worker.owner_id)
    await worker._execute(claimed)
    execute.assert_awaited_once()
    result = await sync_to_async(Commands.get)(queued.id)
    assert Commands.decode_result(result) == {"ok": True, "value": "already performed"}
    assert calls == 2


@pytest.mark.parametrize(
    "settings",
    [WorkerSettings(max_admissions=0), WorkerSettings(max_controls=0)],
)
def test_command_capacities_must_be_positive(execution_guards, settings) -> None:
    with pytest.raises(ValueError, match="capacities must be positive"):
        worker_for(service_double(), execution_guards, settings=settings)


def _recorded_jobs(
    events: list[str], *, notifications_error: Exception | None = None
) -> SupervisedJobs:
    """Jobs that record their lifecycle; the scheduler runs the recovery hook."""
    scheduler, notifications, recovery = (
        scheduler_double(),
        job_double(),
        job_double(),
    )
    start_scheduler = scheduler.start.side_effect

    async def scheduler_start(*, before_dispatch):
        events.append("scheduler.start")
        await start_scheduler(before_dispatch=before_dispatch)

    scheduler.start.side_effect = scheduler_start
    for name, job in (
        ("scheduler", scheduler),
        ("notifications", notifications),
        ("recovery", recovery),
    ):
        job.stop.side_effect = lambda name=name: events.append(f"{name}.stop")
    notifications.start.side_effect = notifications_error or (
        lambda: events.append("notifications.start")
    )
    recovery.start.side_effect = lambda: events.append("recovery.start")
    return SupervisedJobs(
        scheduler=scheduler, notifications=notifications, recovery=recovery
    )


def _recording_settings(events: list[str]) -> WorkerSettings:
    return WorkerSettings(
        start_transport=AsyncMock(side_effect=lambda: events.append("transport.start")),
        stop_transport=AsyncMock(side_effect=lambda: events.append("transport.stop")),
        interval=0.001,
    )


@pytest.mark.django_db(transaction=True)
async def test_start_repairs_claimed_commands_before_publishing_presence(
    execution_guards,
):
    events: list[str] = []
    crashed_owner = uuid.uuid4()
    stale = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    await sync_to_async(claim)(crashed_owner)
    await sync_to_async(ExecutionHeartbeatRepository.beat)(crashed_owner)
    await sync_to_async(expire_presence)(crashed_owner)
    shutdown_runs = AsyncMock(side_effect=lambda: events.append("shutdown_runs"))
    worker = worker_for(
        service_double(shutdown_runs=shutdown_runs),
        execution_guards,
        jobs=_recorded_jobs(events),
        settings=_recording_settings(events),
    )

    await worker.start()
    await worker.start()
    try:
        assert events == [
            "transport.start",
            "scheduler.start",
            "recovery.start",
            "notifications.start",
        ]
        repaired = await sync_to_async(Commands.get)(stale.id)
        assert failure_code(repaired) == "execution_interrupted"
        assert await sync_to_async(ExecutionHeartbeatRepository.is_alive)(
            worker.owner_id
        )
        assert not await sync_to_async(
            HarnessExecutionHeartbeat.objects.filter(owner_id=crashed_owner).exists
        )()
    finally:
        await worker.stop()

    assert events[4:] == [
        "scheduler.stop",
        "notifications.stop",
        "recovery.stop",
        "shutdown_runs",
        "transport.stop",
    ]
    assert not await sync_to_async(ExecutionHeartbeatRepository.is_alive)(
        worker.owner_id
    )


@pytest.mark.django_db(transaction=True)
async def test_a_failed_start_stops_every_job_and_keeps_process_ownership(
    execution_guards,
):
    events: list[str] = []
    jobs = _recorded_jobs(
        events, notifications_error=RuntimeError("push relay unavailable")
    )
    worker = worker_for(
        service_double(),
        execution_guards,
        jobs=jobs,
        settings=_recording_settings(events),
    )

    with pytest.raises(RuntimeError, match="push relay unavailable"):
        await worker.start()

    assert events[-4:] == [
        "notifications.stop",
        "recovery.stop",
        "scheduler.stop",
        "transport.stop",
    ]
    assert worker._poller is None
    assert not await sync_to_async(ExecutionHeartbeatRepository.is_alive)(
        worker.owner_id
    )
    with pytest.raises(RuntimeError, match="Another live execution process"):
        execution_guards().acquire()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            ValueError("Unknown command"),
            {
                "type": "ValueError",
                "code": "execution_failed",
                "message": "Unknown command",
            },
        ),
        (
            NotFoundError("HarnessSession", "s-1"),
            {
                "type": "NotFoundError",
                "code": "not_found",
                "message": "HarnessSession 's-1' not found",
                "resource": "HarnessSession",
                "identifier": "s-1",
            },
        ),
        (
            RuntimeError("token sk-secret leaked"),
            {
                "type": "RuntimeError",
                "code": "execution_failed",
                "message": "Execution request failed",
            },
        ),
    ],
)
async def test_a_failed_command_replies_with_its_error_kind(
    execution_guards, error, expected
):
    worker = worker_for(service_double(), execution_guards)
    worker.dispatcher.execute = AsyncMock(side_effect=error)
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(worker.owner_id)

    with capture_logs() as logs:
        await worker._execute(claimed)

    result = Commands.decode_result(await sync_to_async(Commands.get)(queued.id))
    assert result == {"ok": False, "error": expected}
    logged = [log["event"] for log in logs]
    unexpected = not isinstance(error, (ValueError, NotFoundError))
    assert logged == (["harness_command_failed"] if unexpected else [])


class _FlakyHeartbeats(ExecutionHeartbeatRepository):
    beats = 0

    @staticmethod
    @override
    def beat(owner_id: uuid.UUID) -> None:
        _FlakyHeartbeats.beats += 1
        if _FlakyHeartbeats.beats == 2:
            raise OperationalError("database is locked")
        ExecutionHeartbeatRepository.beat(owner_id)

    @staticmethod
    @override
    def remove(owner_id: uuid.UUID) -> None:
        raise OperationalError("database is locked")


@pytest.mark.django_db(transaction=True)
async def test_presence_failures_are_logged_and_never_stop_the_worker(
    execution_guards,
):
    _FlakyHeartbeats.beats = 0
    shutdown_runs = AsyncMock()
    worker = worker_for(service_double(shutdown_runs=shutdown_runs), execution_guards)
    worker.heartbeats = _FlakyHeartbeats
    worker.heartbeat_interval = 0.001

    with capture_logs() as logs:
        await worker.start()
        try:
            await poll_until(lambda: _FlakyHeartbeats.beats >= 4)
        finally:
            await worker.stop()

    events = [log["event"] for log in logs]
    assert "harness_execution_heartbeat_failed" in events
    assert events[-1] == "harness_execution_heartbeat_remove_failed"
    shutdown_runs.assert_awaited_once()


@pytest.mark.django_db(transaction=True)
async def test_a_failed_poll_is_logged_and_polling_goes_on(execution_guards):
    claims = 0

    class FlakyClaims(Commands):
        @classmethod
        @override
        def claim(
            cls, owner_id: uuid.UUID, *, allowed_kinds: Collection[str] | None = None
        ) -> HarnessCommand | None:
            nonlocal claims
            claims += 1
            if claims == 1:
                raise OperationalError("database is locked")
            return Commands.claim(owner_id, allowed_kinds=allowed_kinds)

    worker = worker_for(service_double(), execution_guards)
    worker.repository = FlakyClaims
    worker.dispatcher.execute = AsyncMock(return_value="done")
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})

    with capture_logs() as logs:
        await worker.start()
        try:
            await poll_until(
                lambda: Commands.get(queued.id).state == HarnessCommand.State.COMPLETED
            )
        finally:
            await worker.stop()

    assert Commands.decode_result(await sync_to_async(Commands.get)(queued.id)) == {
        "ok": True,
        "value": "done",
    }
    assert [log["event"] for log in logs].count("harness_command_poll_failed") == 1


async def test_capacity_decides_which_command_kinds_are_claimed(execution_guards):
    worker = worker_for(
        service_double(),
        execution_guards,
        settings=WorkerSettings(max_admissions=1, max_controls=1),
    )
    assert worker._allowed_kinds() == ADMISSION_COMMAND_KINDS | CONTROL_COMMAND_KINDS

    held = asyncio.Event()

    async def hold() -> None:
        await held.wait()

    admission = asyncio.create_task(hold())
    worker._commands[admission] = HarnessCommand(kind="start")
    assert worker._allowed_kinds() == CONTROL_COMMAND_KINDS

    control = asyncio.create_task(hold())
    worker._commands[control] = HarnessCommand(kind="abort")
    assert worker._allowed_kinds() == set()

    del worker._commands[admission]
    assert worker._allowed_kinds() == ADMISSION_COMMAND_KINDS
    held.set()
    await asyncio.gather(admission, control)
