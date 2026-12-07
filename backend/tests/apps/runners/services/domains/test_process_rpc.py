"""Process RPCs: correlated replies from the owning runner, bounded waits."""

from __future__ import annotations

import uuid

import pytest

from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.process_rpc import process_log_paths
from common.exceptions import ConflictError
from common.generated import realtime_runner as protocol
from tests.apps.runners.factories import create_runner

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
