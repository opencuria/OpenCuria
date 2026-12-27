"""Durable command ownership and independent execution lifetime contracts."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Mapping
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from pydantic import JsonValue
from typing_extensions import override

from apps.harness.contracts.runs import EditOptions, StartRunOptions
from apps.harness.execution.commands import (
    HarnessCommandClient,
    HarnessCommandDispatcher,
    RemoteHarnessService,
    error_kind,
)
from apps.harness.json_types import JsonObject, parse_object
from apps.harness.models.commands import HarnessCommand
from apps.harness.models.sessions import HarnessSession
from apps.harness.services import HarnessService
from common.exceptions import ConflictError, NotFoundError, ServiceError
from tests.apps.harness.execution.commands_fixtures import (
    HeldProvider,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import create_session, poll_until


@pytest.mark.django_db(transaction=True)
async def test_api_waiter_can_disappear_without_cancelling_native_run(
    harness_workspace,
):
    provider = HeldProvider()
    service = HarnessService(provider_factory=lambda _org: provider, emit=AsyncMock())
    worker = worker_for(service)
    session = await sync_to_async(create_session)(harness_workspace)
    api = RemoteHarnessService(
        HarnessService(), client=HarnessCommandClient(interval=0.001)
    )
    first_api = asyncio.create_task(
        api.start_run(
            session, "hello", StartRunOptions(organization_id=session.organization_id)
        )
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


class _SubmittedError(Exception):
    """Stops the remote facade once it has submitted its command."""


class _CapturingClient(HarnessCommandClient):
    """Records what the API process would enqueue (as stored JSON)."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, JsonObject]] = []

    @override
    async def call(
        self,
        kind: str,
        payload: Mapping[str, object],
        *,
        session_id: uuid.UUID | None = None,
    ) -> JsonValue:
        self.sent.append((kind, parse_object(json.dumps(payload))))
        raise _SubmittedError


def _session() -> HarnessSession:
    return HarnessSession(
        id=uuid.uuid4(),
        mode="build",
        agent_name="build",
        model="first-model",
        reasoning_effort="high",
        harness_id="native",
    )


async def test_run_options_cross_the_durable_command_unchanged() -> None:
    session = _session()
    options = StartRunOptions(
        organization_id=uuid.uuid4(),
        workspace_id="ws-1",
        user_id=7,
        skill_ids=["a"],
        scheduled=True,
        account_ids={"openrouter": "acc-1"},
        max_depth=2,
        edit_message_id=uuid.uuid4(),
    )
    client = _CapturingClient()
    with pytest.raises(_SubmittedError):
        await RemoteHarnessService(HarnessService(), client=client).start_run(
            session, "hello", options
        )
    start_run = AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4()))
    service = service_double(
        conversations=SimpleNamespace(get_session=Mock(return_value=session)),
        start_run=start_run,
    )
    ((kind, payload),) = client.sent

    await HarnessCommandDispatcher(service).execute(kind, payload)

    start_run.assert_awaited_once_with(session, "hello", options)
    options_payload = payload["options"]
    assert isinstance(options_payload, dict)
    with pytest.raises(ValueError, match="Invalid harness command payload: start"):
        await HarnessCommandDispatcher(service).execute(
            kind, {**payload, "options": {**options_payload, "user_id": "nobody"}}
        )


@pytest.mark.parametrize("skill_ids", [None, ["first-skill"]])
async def test_edit_options_keep_the_submission_time_choices(
    monkeypatch, skill_ids
) -> None:
    session = _session()
    message_id = uuid.uuid4()
    client = _CapturingClient()
    remote = RemoteHarnessService(HarnessService(), client=client)
    monkeypatch.setattr(
        remote, "conversations", SimpleNamespace(get_session=lambda _id: session)
    )
    with pytest.raises(_SubmittedError):
        await remote.edit_user_message(
            session.id,
            message_id=message_id,
            prompt="again",
            options=EditOptions(model="second-model", skill_ids=skill_ids, user_id=7),
        )
    edit = AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4()))
    service = service_double(
        conversations=SimpleNamespace(get_session=Mock(return_value=session)),
        edit_user_message=edit,
    )
    ((kind, payload),) = client.sent

    await HarnessCommandDispatcher(service).execute(kind, payload)

    edit.assert_awaited_once_with(
        session.id,
        message_id=message_id,
        prompt="again",
        options=EditOptions(
            mode="build",
            model="second-model",
            reasoning_effort="high",
            skill_ids=skill_ids,
            user_id=7,
        ),
    )


def test_a_failure_crosses_the_command_as_the_closest_type_callers_know() -> None:
    class RunMovedError(ConflictError):
        """A conflict only the worker knows more precisely."""

    assert error_kind(RunMovedError("moved")) == "ConflictError"
    assert error_kind(NotFoundError("Run", "1")) == "NotFoundError"
    assert error_kind(ZeroDivisionError()) == "ZeroDivisionError"


@pytest.mark.django_db(transaction=True)
async def test_a_reply_that_names_nothing_usable_is_an_error_of_its_own() -> None:
    """The worker may run another release, and a chat may be gone meanwhile."""
    client = Mock(call=AsyncMock(return_value={"id": "1"}))
    facade = RemoteHarnessService(HarnessService(), client=client)
    session = _session()
    with pytest.raises(ServiceError, match="not an identifier"):
        await facade.abort_run(session.id)
    client.call.return_value = str(uuid.uuid4())
    with pytest.raises(NotFoundError, match="HarnessSession"):
        await facade.abort_run(session.id)
    with pytest.raises(ServiceError, match="not a steer"):
        await facade.steer_run(session, "hello")
