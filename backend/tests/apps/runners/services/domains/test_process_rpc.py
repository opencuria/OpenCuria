"""Process RPCs: correlated replies from the owning runner, bounded waits."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.process_rpc import ProcessRpc, process_log_paths
from apps.runners.services.infra.rpc_registry import (
    PendingProcessRequest,
    RpcRegistryService,
)
from common.exceptions import ConflictError
from common.generated import realtime_runner as protocol
from common.generated import realtime_runner as runner_events
from tests.apps.runners.factories import create_runner
from tests.support.runner_links import RunnerRow

pytestmark = pytest.mark.django_db(transaction=True)

GET = protocol.HARNESS_PROCESS_GET
GET_RESULT = protocol.HARNESS_PROCESS_GET_RESULT


def test_every_run_gets_its_own_log_and_exit_file():
    process_id = uuid.UUID(int=5)
    assert process_log_paths(process_id, 3) == (
        f"/workspace/.opencuria/processes/{process_id}_r3.log",
        f"/workspace/.opencuria/processes/{process_id}_r3.exit",
    )


def _payload(workspace, request_id: str = "req") -> protocol.ProcessRequest:
    return {"workspace_id": str(workspace.id), "request_id": request_id}


async def test_a_reply_from_the_owning_runner_answers_the_call(
    service: RunnerService, sio_mock, runner, workspace
):
    rpc = service.process_rpc
    reply = {**_payload(workspace), "process": {"name": "web"}}

    async def answer(*_args: object, **_kwargs: object) -> None:
        assert rpc.handle_reply(GET_RESULT, reply, runner_id=str(runner.id))

    sio_mock.emit.side_effect = answer
    result = await rpc.call(
        request_id="req",
        event=GET,
        payload=_payload(workspace),
        runner=runner,
        budget_seconds=5,
    )
    assert result == reply
    assert sio_mock.emit.await_args.args[:2] == (GET, _payload(workspace))
    assert service.rpc_registry.process_pending == {}


async def test_an_unanswered_call_times_out_and_forgets_its_waiter(
    service: RunnerService, runner, workspace
):
    with pytest.raises(ConflictError, match="did not respond to 'harness:process_get'"):
        await service.process_rpc.call(
            request_id="req",
            event=GET,
            payload=_payload(workspace),
            runner=runner,
            budget_seconds=0.01,
        )
    assert service.rpc_registry.process_pending == {}
    assert not service.process_rpc.handle_reply(
        GET_RESULT, _payload(workspace), runner_id=str(runner.id)
    )


async def test_a_failed_emit_forgets_its_waiter(
    service: RunnerService, sio_mock, runner, workspace
):
    sio_mock.emit.side_effect = ConnectionError("gone")
    with pytest.raises(ConnectionError):
        await service.process_rpc.call(
            request_id="req",
            event=GET,
            payload=_payload(workspace),
            runner=runner,
            budget_seconds=5,
        )
    assert service.rpc_registry.process_pending == {}


@pytest.mark.parametrize(
    "case",
    [
        "unknown_event",
        "not_an_object",
        "no_request_id",
        "unknown_request",
        "other_workspace",
        "other_result_event",
        "other_runner",
        "workspace_of_another_runner",
        "new_owner_answers_a_request_sent_before_the_move",
    ],
)
async def test_replies_that_do_not_match_their_request_are_dropped(
    service: RunnerService, sio_mock, runner, user, workspace, case
):
    rpc = service.process_rpc
    other_runner = create_runner(runner.organization)
    event, data, sender = GET_RESULT, dict(_payload(workspace)), str(runner.id)
    match case:
        case "unknown_event":
            event = "harness:process_unknown_result"
        case "not_an_object":
            data = ["req"]
        case "no_request_id":
            data.pop("request_id")
        case "unknown_request":
            data["request_id"] = "other"
        case "other_workspace":
            data["workspace_id"] = str(uuid.uuid4())
        case "other_result_event":
            event = protocol.HARNESS_PROCESS_LIST_RESULT
        case "other_runner":
            sender = str(other_runner.id)
        case "workspace_of_another_runner":
            workspace.runner = other_runner
            await workspace.asave(update_fields=["runner"])
        case _:  # the request went to the old owner
            sender = str(other_runner.id)
            workspace.runner = other_runner
            await workspace.asave(update_fields=["runner"])
    accepted: list[bool] = []

    async def answer(*_args: object, **_kwargs: object) -> None:
        accepted.append(rpc.handle_reply(event, data, runner_id=sender))

    sio_mock.emit.side_effect = answer
    with pytest.raises(ConflictError):
        await rpc.call(
            request_id="req",
            event=GET,
            payload=_payload(workspace),
            runner=runner,
            budget_seconds=0.05,
        )
    assert accepted == [False]


async def test_replies_without_a_runner_identity_skip_the_ownership_check(
    service: RunnerService, sio_mock, runner, workspace
):
    rpc = service.process_rpc

    async def answer(*_args: object, **_kwargs: object) -> None:
        assert rpc.handle_reply(GET_RESULT, _payload(workspace), runner_id=None)

    sio_mock.emit.side_effect = answer
    assert await rpc.call(
        request_id="req",
        event=GET,
        payload=_payload(workspace),
        runner=runner,
        budget_seconds=5,
    ) == _payload(workspace)


def _rpc_service(
    transport=None, ownership=None, runner: RunnerRow | None = None
) -> ProcessRpc:
    """The process RPC alone, with a real reply registry and runner links."""
    infra: Any = SimpleNamespace(
        ownership=ownership or Mock(),
        rpc_registry=RpcRegistryService(),
        runner_links=(runner or RunnerRow()).links,
        runner_transport=transport or AsyncMock(),
    )
    return ProcessRpc(infra)


@pytest.mark.parametrize("failure", ["timeout", "transport", "cancel"])
async def test_unsuccessful_delivery_leaves_no_pending_request(failure):
    transport = AsyncMock()
    runner = RunnerRow()
    service = _rpc_service(transport, runner=runner)
    pending = []

    async def deliver(*_args):
        pending.append(service.rpc_registry.process_pending["request"].future)
        if failure == "transport":
            raise RuntimeError("connection lost")
        if failure == "cancel":
            raise asyncio.CancelledError()

    transport.emit_to_runner.side_effect = deliver
    expected = {
        "timeout": ConflictError,
        "transport": RuntimeError,
        "cancel": asyncio.CancelledError,
    }[failure]

    with pytest.raises(expected):
        await service.call(
            request_id="request",
            event=runner_events.HARNESS_PROCESS_LIST,
            payload={"workspace_id": str(uuid.uuid4()), "request_id": "request"},
            runner=runner.read(),
            budget_seconds=0.05,
        )

    assert service.rpc_registry.process_pending == {}
    assert pending[0].cancelled()


@pytest.mark.parametrize(
    "mismatch", ["workspace", "operation", "runner", "no_workspace", "bad_workspace"]
)
async def test_replies_must_match_the_request_context(mismatch):
    """Another reply on the same runner cannot settle the wrong operation."""
    ownership = Mock()
    service = _rpc_service(ownership=ownership)
    runner_id, workspace_id = str(uuid.uuid4()), str(uuid.uuid4())
    future = asyncio.get_running_loop().create_future()
    service.rpc_registry.process_pending["request"] = PendingProcessRequest(
        future, workspace_id, "harness:process_start_result", runner_id
    )
    ownership.validate_harness_workspace_runner.return_value = True
    event, sender = "harness:process_start_result", runner_id
    payload: dict[str, object] = {
        "request_id": "request",
        "workspace_id": workspace_id,
        "pid": 123,
    }
    if mismatch == "workspace":
        payload["workspace_id"] = str(uuid.uuid4())
    elif mismatch == "operation":
        event = "harness:process_stop_result"
    elif mismatch == "runner":
        sender = str(uuid.uuid4())
    else:
        payload["workspace_id"] = None if mismatch == "no_workspace" else "not-a-uuid"

    assert not service.handle_reply(event, dict(payload), runner_id=sender)
    assert not future.done()
    ownership.validate_harness_workspace_runner.assert_not_called()

    payload["workspace_id"] = workspace_id
    assert service.handle_reply(
        "harness:process_start_result", payload, runner_id=runner_id
    )
    assert future.result()["pid"] == 123


async def test_replies_need_the_workspace_owner_and_a_live_waiter():
    ownership = Mock()
    service = _rpc_service(ownership=ownership)
    future = asyncio.get_running_loop().create_future()
    workspace_id, runner_id = str(uuid.uuid4()), str(uuid.uuid4())
    service.rpc_registry.process_pending["request"] = PendingProcessRequest(
        future, workspace_id, "harness:process_start_result", runner_id
    )
    payload = {"request_id": "request", "workspace_id": workspace_id}
    ownership.validate_harness_workspace_runner.return_value = False

    assert not service.handle_reply(
        "harness:process_start_result", payload, runner_id=runner_id
    )
    assert not future.done()
    ownership.validate_harness_workspace_runner.return_value = True
    assert service.handle_reply(
        "harness:process_start_result", payload, runner_id=runner_id
    )
    assert future.result() is payload
    assert not service.handle_reply("harness:process_start_result", payload)


async def test_a_call_outlives_a_reconnect_and_confirms_its_reply():
    """The request is sent again with its id; the runner may forget the reply."""
    transport = AsyncMock()
    runner = RunnerRow()
    service = _rpc_service(transport, runner=runner)
    payload: runner_events.ProcessRequest = {
        "workspace_id": str(uuid.uuid4()),
        "request_id": "request",
    }

    async def deliver(_runner, _event, _payload):
        if transport.emit_to_runner.await_count == 1:
            runner.disconnect()
            runner.connect("process-2")
            return
        assert service.handle_reply(
            "harness:process_list_result", {**payload, "processes": []}
        )

    transport.emit_to_runner.side_effect = deliver
    result = await service.call(
        request_id="request",
        event=runner_events.HARNESS_PROCESS_LIST,
        payload=payload,
        runner=runner.read(),
        budget_seconds=2,
    )
    await asyncio.sleep(0)

    assert result["processes"] == []
    sent = [call.args[1:] for call in transport.emit_to_runner.await_args_list]
    assert sent == [(runner_events.HARNESS_PROCESS_LIST, payload)] * 2
    assert runner.acknowledged == ["request"]


async def test_an_interrupted_call_says_that_its_outcome_is_unknown():
    transport = AsyncMock()
    runner = RunnerRow()
    service = _rpc_service(transport, runner=runner)
    payload: runner_events.ProcessRequest = {
        "workspace_id": str(uuid.uuid4()),
        "request_id": "request",
    }

    async def deliver(*_args):
        reply = {**payload, "error": "interrupted", "code": "interrupted"}
        assert service.handle_reply("harness:process_stop_result", reply)

    transport.emit_to_runner.side_effect = deliver
    result = await service.call(
        request_id="request",
        event=runner_events.HARNESS_PROCESS_STOP,
        payload=payload,
        runner=runner.read(),
        budget_seconds=2,
    )
    assert "cannot tell whether it took effect" in str(result["error"])
