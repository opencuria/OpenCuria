"""One worker's command lane: polling, replies, capacity and moved requests."""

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
from apps.harness.contracts.steering import STEER_QUEUE_FULL_CODE
from apps.harness.execution.command_lane import CommandLane
from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import (
    ADMISSION_COMMAND_KINDS,
    CONTROL_COMMAND_KINDS,
    HarnessCommand,
    HarnessExecutionHeartbeat,
)
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.run_fence import RunOwnershipLostError
from common.exceptions import ConflictError, NotFoundError
from tests.apps.harness.execution.commands_fixtures import (
    claim,
    failure_code,
    lane_for,
    move,
    present,
    running,
    service_double,
)
from tests.apps.harness.support.commits import CommitBarrier
from tests.apps.harness.support.helpers import create_session, poll_until


@pytest.mark.django_db(transaction=True)
async def test_control_proceeds_while_an_admission_waits_and_a_stop_settles_both():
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
    )
    lane = await lane_for(service)
    lane.start()
    start = await sync_to_async(Commands.enqueue)(
        "start", {"session_id": str(session_id), "prompt": "hello"}
    )
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert lane.busy
        client = HarnessCommandClient(interval=0.001)
        assert await asyncio.wait_for(
            client.call("abort", {"session_id": str(session_id)}), 3
        ) == str(session_id)
        await asyncio.wait_for(lane.stop(), 3)
        completed = await sync_to_async(Commands.get)(start.id)
        assert completed.state == HarnessCommand.State.COMPLETED
        assert failure_code(completed) == "execution_interrupted"
        assert not lane.busy
    finally:
        gate.set()
        await lane.stop()


@pytest.mark.django_db(transaction=True)
async def test_a_command_cancelled_before_its_entry_is_completed_by_the_lane():
    lane = await lane_for(service_double())
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(lane.owner_id)
    entered = False

    async def never_entered():
        nonlocal entered
        entered = True

    task = asyncio.create_task(never_entered())
    lane._commands[task] = claimed
    await lane.stop()
    result = await sync_to_async(Commands.get)(queued.id)
    assert not entered
    assert result.state == HarnessCommand.State.COMPLETED
    assert failure_code(result) == "execution_interrupted"


@pytest.mark.django_db(transaction=True)
async def test_result_storage_failure_retries_reply_without_repeating_effect():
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

    lane = await lane_for(service_double())
    lane.repository = Storage
    execute = AsyncMock(return_value="already performed")
    lane.dispatcher.execute = execute
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(lane.owner_id)
    await lane._execute(claimed)
    execute.assert_awaited_once()
    result = await sync_to_async(Commands.get)(queued.id)
    assert Commands.decode_result(result) == {"ok": True, "value": "already performed"}
    assert calls == 2


@pytest.mark.parametrize("limits", [{"max_admissions": 0}, {"max_controls": 0}])
def test_command_capacities_must_be_positive(limits) -> None:
    with pytest.raises(ValueError, match="capacities must be positive"):
        CommandLane(service_double(), uuid.uuid4(), **limits)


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
            RunOwnershipLostError(),
            {
                "type": "ConflictError",
                "code": "run_ownership_lost",
                "message": "The run belongs to another execution worker",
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
async def test_a_failed_command_replies_with_its_error_kind(error, expected):
    lane = await lane_for(service_double())
    lane.dispatcher.execute = AsyncMock(side_effect=error)
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(lane.owner_id)

    with capture_logs() as logs:
        await lane._execute(claimed)

    result = Commands.decode_result(await sync_to_async(Commands.get)(queued.id))
    assert result == {"ok": False, "error": expected}
    logged = [log["event"] for log in logs]
    unexpected = isinstance(error, RuntimeError)
    assert logged == (["harness_command_failed"] if unexpected else [])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("kind", "error", "undelivered"),
    [
        ("steer", RuntimeError("boom"), True),
        ("steer", OperationalError("away"), True),
        ("steer", ValueError("Unknown skill"), True),
        # Its run may have it, and so may the run of a request that was cut off.
        ("steer", RunOwnershipLostError(), None),
        ("steer", asyncio.CancelledError(), None),
        ("start", RuntimeError("boom"), None),
    ],
)
async def test_a_failed_steer_tells_that_no_run_has_it(kind, error, undelivered):
    lane = await lane_for(service_double())
    lane.dispatcher.execute = AsyncMock(side_effect=error)
    queued = await sync_to_async(Commands.enqueue)(kind, {"prompt": "hello"})
    await lane._execute(await sync_to_async(claim)(lane.owner_id))
    result = Commands.decode_result(await sync_to_async(Commands.get)(queued.id))
    assert result["ok"] is False
    assert result["error"].get("undelivered") is undelivered


@pytest.mark.django_db(transaction=True)
async def test_a_failed_poll_is_logged_and_polling_goes_on():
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

    lane = await lane_for(service_double())
    lane.repository = FlakyClaims
    lane.dispatcher.execute = AsyncMock(return_value="done")
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})

    with capture_logs() as logs:
        lane.start()
        try:
            await poll_until(
                lambda: Commands.get(queued.id).state == HarnessCommand.State.COMPLETED
            )
        finally:
            await lane.stop()

    assert Commands.decode_result(await sync_to_async(Commands.get)(queued.id)) == {
        "ok": True,
        "value": "done",
    }
    assert [log["event"] for log in logs].count("harness_command_poll_failed") == 1


@pytest.mark.django_db(transaction=True)
async def test_waiting_for_admissions_covers_a_claim_that_has_just_committed():
    """A stopping worker lets every start it claimed begin its run."""
    claimed = CommitBarrier()

    class SlowClaims(Commands):
        @classmethod
        @override
        def claim(
            cls, owner_id: uuid.UUID, *, allowed_kinds: Collection[str] | None = None
        ) -> HarnessCommand | None:
            row = super().claim(owner_id, allowed_kinds=allowed_kinds)
            if row is not None and row.kind == "start":
                claimed.wait_after_commit()
            return row

    begun, answered = asyncio.Event(), asyncio.Event()

    async def execute(kind: str, payload: JsonObject) -> str:
        del payload
        await (begun if kind == "start" else answered).wait()
        return kind

    lane = await lane_for(service_double())
    lane.repository = SlowClaims
    lane.dispatcher.execute = execute
    control = await sync_to_async(Commands.enqueue)("steer", {})
    lane.start()
    try:
        await poll_until(lambda: lane.busy)
        start = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
        await poll_until(claimed.committed.is_set)
        waiting = asyncio.create_task(lane.finish_admissions())
        done, _ = await asyncio.wait({waiting}, timeout=0.02)
        assert not done
        claimed.release.set()
        done, _ = await asyncio.wait({waiting}, timeout=0.05)
        assert not done
        begun.set()
        await asyncio.wait_for(waiting, 3)
        row = await sync_to_async(Commands.get)(start.id)
        assert row.state == HarnessCommand.State.COMPLETED
        # An answer of the user in progress does not hold the runs back.
        row = await sync_to_async(Commands.get)(control.id)
        assert row.state == HarnessCommand.State.CLAIMED
    finally:
        claimed.release.set()
        answered.set()
        await lane.stop()


async def test_capacity_decides_which_command_kinds_are_claimed():
    lane = CommandLane(service_double(), uuid.uuid4(), max_admissions=1, max_controls=1)
    assert lane._allowed_kinds() == ADMISSION_COMMAND_KINDS | CONTROL_COMMAND_KINDS

    held = asyncio.Event()

    async def hold() -> None:
        await held.wait()

    admission = asyncio.create_task(hold())
    lane._commands[admission] = HarnessCommand(kind="start")
    assert lane._allowed_kinds() == CONTROL_COMMAND_KINDS

    control = asyncio.create_task(hold())
    lane._commands[control] = HarnessCommand(kind="abort")
    assert lane._allowed_kinds() == set()

    del lane._commands[admission]
    assert lane._allowed_kinds() == ADMISSION_COMMAND_KINDS
    held.set()
    await asyncio.gather(admission, control)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "refusal", [ConflictError("no active run", code="no_active_run"), "lost fence"]
)
async def test_a_control_whose_run_moved_goes_back_and_its_new_owner_answers(
    harness_workspace, refusal
):
    """Between a claim and its effect the run may move to another worker."""
    session = await sync_to_async(create_session)(harness_workspace)
    first = await lane_for(service_double())
    second_owner = await sync_to_async(present)()
    second = CommandLane(service_double(), second_owner, interval=0.001)
    run = await sync_to_async(running)(session, first.owner_id)
    queued = await sync_to_async(Commands.enqueue)(
        "steer", {"session_id": str(session.id), "prompt": "go on"}
    )
    claimed = await sync_to_async(claim)(first.owner_id)

    async def refuse(*_args: object) -> object:
        await sync_to_async(move)(run, second_owner)
        raise RunOwnershipLostError if refusal == "lost fence" else refusal

    first.dispatcher.execute = AsyncMock(side_effect=refuse)
    await first._execute(claimed)

    returned = await sync_to_async(Commands.get)(queued.id)
    assert (returned.state, returned.owner_id) == ("queued", None)
    assert await sync_to_async(Commands.claim)(first.owner_id) is None

    second.dispatcher.execute = AsyncMock(return_value="steered")
    await second._execute(await sync_to_async(claim)(second_owner))
    answered = await sync_to_async(Commands.get)(queued.id)
    assert Commands.decode_result(answered) == {"ok": True, "value": "steered"}


@pytest.mark.django_db(transaction=True)
async def test_what_waits_for_a_run_that_leaves_with_its_worker_goes_to_the_next(
    harness_workspace,
):
    """A stop sent while the worker stops still reaches the run."""
    session = await sync_to_async(create_session)(harness_workspace)
    lane = await lane_for(service_double())
    run = await sync_to_async(running)(session, lane.owner_id)
    moved = asyncio.Event()

    async def leave(*_args: object) -> object:
        await moved.wait()
        raise ConflictError("The run left")

    lane.dispatcher.execute = AsyncMock(side_effect=leave)
    stop = await sync_to_async(Commands.enqueue)(
        "abort", {"session_id": str(session.id)}
    )
    lane.start()
    await poll_until(lambda: lane.busy)
    await sync_to_async(move)(run, await sync_to_async(present)())
    ending = asyncio.create_task(lane.finish_controls())
    done, _ = await asyncio.wait({ending}, timeout=0.05)
    assert not done
    # Nothing more is claimed meanwhile, or the end of the lane would cut it off.
    later = await sync_to_async(Commands.enqueue)("delete", {"session_id": ""})
    await asyncio.sleep(0.02)
    moved.set()
    await asyncio.wait_for(ending, 3)
    await lane.stop()
    for request in (stop, later):
        row = await sync_to_async(Commands.get)(request.id)
        assert (row.state, row.owner_id) == ("queued", None)


@pytest.mark.django_db(transaction=True)
async def test_a_lane_that_ends_does_not_hold_a_left_message_back(harness_workspace):
    session = await sync_to_async(create_session)(harness_workspace)
    lane = await lane_for(service_double())
    refusal = ConflictError("full", code=STEER_QUEUE_FULL_CODE)
    execute = AsyncMock(side_effect=refusal)
    lane.dispatcher.execute = execute
    payload: JsonObject = {
        "session_id": str(session.id),
        "prompt": "one more thing",
        "left": True,
    }
    queued = await sync_to_async(Commands.enqueue)("steer", payload)
    lane.start()
    await poll_until(lambda: execute.await_count == 1)
    await asyncio.wait_for(lane.finish_controls(), 0.5)
    row = await sync_to_async(Commands.get)(queued.id)
    assert (row.kind, row.state) == ("start", "queued")


@pytest.mark.django_db(transaction=True)
async def test_a_refusal_by_the_runs_owner_is_the_answer(harness_workspace):
    session = await sync_to_async(create_session)(harness_workspace)
    lane = await lane_for(service_double())
    await sync_to_async(running)(session, lane.owner_id)
    queued = await sync_to_async(Commands.enqueue)(
        "steer", {"session_id": str(session.id), "prompt": "go on"}
    )
    lane.dispatcher.execute = AsyncMock(
        side_effect=ConflictError("Too many messages wait", code="steer_limit")
    )
    await lane._execute(await sync_to_async(claim)(lane.owner_id))
    assert failure_code(await sync_to_async(Commands.get)(queued.id)) == "steer_limit"


@pytest.mark.django_db(transaction=True)
async def test_a_refused_admission_is_never_put_back():
    """Another worker would repeat what the refused start may have begun."""
    lane = await lane_for(service_double())
    lane.dispatcher.execute = AsyncMock(side_effect=ConflictError("busy", code="busy"))
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    claimed = await sync_to_async(claim)(lane.owner_id)
    await sync_to_async(
        HarnessExecutionHeartbeat.objects.filter(owner_id=lane.owner_id).update
    )(state="draining")
    await lane._execute(claimed)
    assert failure_code(await sync_to_async(Commands.get)(queued.id)) == "busy"


@pytest.mark.django_db(transaction=True)
async def test_a_failing_owner_check_still_answers_the_request(harness_workspace):
    class Unreadable(Commands):
        @classmethod
        @override
        def belongs_to(cls, command: HarnessCommand, owner_id: uuid.UUID) -> bool:
            raise OperationalError("connection lost")

    lane = await lane_for(service_double())
    lane.repository = Unreadable
    lane.dispatcher.execute = AsyncMock(side_effect=ConflictError("no", code="no"))
    queued = await sync_to_async(Commands.enqueue)(
        "abort", {"session_id": str(uuid.uuid4())}
    )
    claimed = await sync_to_async(claim)(lane.owner_id)
    with capture_logs() as logs:
        await lane._execute(claimed)
    assert [log["event"] for log in logs] == ["harness_command_put_back_failed"]
    assert failure_code(await sync_to_async(Commands.get)(queued.id)) == "no"
