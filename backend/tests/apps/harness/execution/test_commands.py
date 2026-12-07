"""Durable command ownership and independent execution lifetime contracts."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction
from typing_extensions import override

from apps.harness.contracts.commands import CommandResult
from apps.harness.execution import service as application
from apps.harness.execution.commands import (
    HarnessCommandClient,
    HarnessCommandDispatcher,
    RemoteHarnessService,
)
from apps.harness.execution.worker import SupervisedJobs, WorkerSettings
from apps.harness.models.commands import HarnessCommand
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.services import HarnessService
from common.exceptions import NotFoundError
from tests.apps.harness.execution.commands_fixtures import (
    HeldProvider,
    claim,
    failure_code,
    job_double,
    scheduler_double,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import create_session, poll_until


@pytest.mark.django_db(transaction=True)
def test_command_identity_ownership_and_encryption_are_persistent():
    row = Commands.enqueue("start", {"prompt": "sensitive prompt"})
    assert "sensitive prompt" not in row.payload_encrypted
    assert Commands.decode_payload(row)["prompt"] == "sensitive prompt"
    first_owner, other_owner = uuid.uuid4(), uuid.uuid4()
    claimed = claim(first_owner)
    assert claimed.id == row.id
    assert claimed.state == HarnessCommand.State.CLAIMED
    assert Commands.claim(other_owner) is None
    assert not Commands.complete(row.id, other_owner, {"ok": True, "value": None})
    assert Commands.complete(
        row.id, first_owner, {"ok": True, "value": "private result"}
    )
    result = Commands.get(row.id)
    assert result.payload_encrypted == ""
    assert "private result" not in result.result_encrypted
    assert Commands.decode_result(result) == {"ok": True, "value": "private result"}
    late: CommandResult = {
        "ok": False,
        "error": {"type": "ConflictError", "code": "late", "message": "late"},
    }
    assert not Commands.complete(row.id, first_owner, late)
    with transaction.atomic(), pytest.raises(IntegrityError):
        HarnessCommand.objects.create(
            kind="start", state="claimed", payload_encrypted=""
        )


@pytest.mark.django_db(transaction=True)
def test_crashed_claims_are_settled_without_replaying_effects():
    claimed = Commands.enqueue("start", {"prompt": "one"})
    owner = uuid.uuid4()
    Commands.claim(owner)
    queued = Commands.enqueue("abort", {"session_id": str(uuid.uuid4())})
    assert Commands.interrupt_claimed() == 1
    assert Commands.interrupt_claimed() == 0
    assert failure_code(Commands.get(claimed.id)) == "execution_interrupted"
    assert claim(uuid.uuid4()).id == queued.id


@pytest.mark.django_db(transaction=True)
async def test_api_waiter_can_disappear_without_cancelling_native_run(
    harness_workspace, execution_guards
):
    provider = HeldProvider()
    service = HarnessService(provider_factory=lambda _org: provider, emit=AsyncMock())
    worker = worker_for(service, execution_guards)
    session = await sync_to_async(create_session)(harness_workspace)
    api = RemoteHarnessService(
        HarnessService(), client=HarnessCommandClient(interval=0.001)
    )
    first_api = asyncio.create_task(
        api.start_run(session, "hello", organization_id=session.organization_id)
    )
    try:
        await poll_until(sync_to_async(HarnessCommand.objects.exists))
        first_api.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first_api
        # An API process disappeared after committing intent. The execution
        # owner can still admit it and keep the native task running.
        await worker.start()
        await asyncio.wait_for(provider.entered.wait(), 3)
        assert service.is_running(session.id)
        await asyncio.sleep(0.01)
        assert service.is_running(session.id)
        second_api = RemoteHarnessService(
            HarnessService(), client=HarnessCommandClient(interval=0.001)
        )
        stopped = await asyncio.wait_for(second_api.abort_run(session.id), 3)
        assert stopped.status == "idle"
        assert not service.is_running(session.id)
    finally:
        provider.release.set()
        await worker.stop()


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


async def test_dispatcher_allowlist_and_session_gate_identity():
    session_id, foreign = uuid.uuid4(), uuid.uuid4()
    resolve_permission = AsyncMock(
        side_effect=NotFoundError("PermissionRequest", str(foreign))
    )
    service = service_double(
        conversations=SimpleNamespace(
            get_session=Mock(return_value=SimpleNamespace(id=session_id))
        ),
        interactions=SimpleNamespace(resolve_permission=resolve_permission),
    )
    dispatcher = HarnessCommandDispatcher(service)
    with pytest.raises(ValueError, match="Unknown"):
        await dispatcher.execute("_execute_run", {"session_id": str(session_id)})
    with pytest.raises(NotFoundError):
        await dispatcher.execute(
            "permission",
            {
                "session_id": str(session_id),
                "request_id": str(foreign),
                "response": "once",
            },
        )
    assert resolve_permission.await_args is not None
    assert resolve_permission.await_args.kwargs["request_id"] == foreign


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


@pytest.fixture
def isolated_application(monkeypatch):
    monkeypatch.setattr(application._process, "service", None)


def test_api_default_is_command_submission_without_live_task_ownership(
    isolated_application,
) -> None:
    service = application.get_harness_service()
    assert isinstance(service, RemoteHarnessService)
    assert service is application.get_harness_service()
    assert not service._reads.run_registry.records
    with pytest.raises(RuntimeError, match="already configured"):
        application.configure_execution_service(HarnessService())


def test_execution_owner_must_be_installed_before_any_api_facade(
    isolated_application,
) -> None:
    service = HarnessService()
    application.configure_execution_service(service)
    assert application.get_harness_service() is service
    application.configure_execution_service(service)
    with pytest.raises(RuntimeError, match="already configured"):
        application.configure_execution_service(HarnessService())
