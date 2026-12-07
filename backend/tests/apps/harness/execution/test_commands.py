"""Durable command ownership and independent execution lifetime contracts."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.execution import service as application
from apps.harness.execution.commands import (
    HarnessCommandClient,
    HarnessCommandDispatcher,
    RemoteHarnessService,
)
from apps.harness.models.commands import HarnessCommand
from apps.harness.services import HarnessService
from common.exceptions import NotFoundError
from tests.apps.harness.execution.commands_fixtures import (
    HeldProvider,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import create_session, poll_until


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
