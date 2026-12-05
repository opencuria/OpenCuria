"""Control commands against queued, claimed and registered run admissions."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.models.commands import HarnessCommand
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.services import HarnessService
from apps.harness.tests.execution.commands_support import HeldProvider, worker_for
from apps.harness.tests.helpers import create_session


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("control_kind", [None, "abort", "delete"])
async def test_shutdown_during_completion_backoff_preserves_success(
    execution_guards, monkeypatch, control_kind
):
    """A cancelled reply waiter cannot turn already performed effects into failure."""
    from django.db import OperationalError

    calls = 0
    backoff_entered = asyncio.Event()
    retry_storage = asyncio.Event()
    original_sleep = asyncio.sleep
    interval = 0.1234567

    async def controlled_sleep(delay):
        if delay == interval:
            backoff_entered.set()
            await retry_storage.wait()
        else:
            await original_sleep(delay)

    class Storage(Commands):
        @staticmethod
        def complete(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("temporary storage outage")
            return Commands.complete(*args)

    worker = worker_for(SimpleNamespace(), execution_guards)
    worker.repository = Storage
    worker.interval = interval
    worker.dispatcher.execute = AsyncMock(return_value="effect already succeeded")
    session_id = uuid.uuid4()
    queued = await sync_to_async(Commands.enqueue)(
        "start", {"session_id": str(session_id), "prompt": "hello"}
    )
    claimed = await sync_to_async(Commands.claim)(worker.owner_id)
    monkeypatch.setattr("apps.harness.execution.worker.asyncio.sleep", controlled_sleep)
    command = asyncio.create_task(worker._execute(claimed))
    worker._commands[command] = claimed
    try:
        await asyncio.wait_for(backoff_entered.wait(), 3)
        if control_kind is None:
            stopping = asyncio.create_task(worker.stop())
        else:
            await sync_to_async(Commands.enqueue)(
                control_kind, {"session_id": str(session_id)}
            )
            claimed_control = await sync_to_async(Commands.claim)(
                worker.owner_id, allowed_kinds={control_kind}
            )
            stopping = asyncio.create_task(worker._execute(claimed_control))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(stopping), 0.02)
        # A second stop/caller cancellation must still retain the same outcome.
        command.cancel()
        assert not command.done()
        assert (await sync_to_async(Commands.get)(queued.id)).state == "claimed"
        retry_storage.set()
        await asyncio.wait_for(stopping, 3)
        result = await sync_to_async(Commands.get)(queued.id)
        assert Commands.decode_result(result) == {
            "ok": True,
            "value": "effect already succeeded",
        }
        assert worker.dispatcher.execute.await_count == (
            1 if control_kind is None else 2
        )
        assert calls == (2 if control_kind is None else 3)
    finally:
        retry_storage.set()
        await asyncio.gather(command, return_exceptions=True)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["abort", "delete"])
def test_prioritized_control_fences_only_earlier_queued_admissions(kind):
    session_id, other_session = uuid.uuid4(), uuid.uuid4()
    running = Commands.enqueue("start", {"session_id": str(session_id)})
    owner = uuid.uuid4()
    assert Commands.claim(owner).id == running.id
    earlier = [
        Commands.enqueue(name, {"session_id": str(session_id)})
        for name in ("start", "edit")
    ]
    unrelated = Commands.enqueue("start", {"session_id": str(other_session)})
    control = Commands.enqueue(kind, {"session_id": str(session_id)})
    later = Commands.enqueue("start", {"session_id": str(session_id)})
    assert Commands.claim(owner, allowed_kinds={kind}).id == control.id
    for row in earlier:
        result = Commands.get(row.id)
        assert result.state == "completed"
        assert Commands.decode_result(result)["error"]["code"] == "execution_superseded"
    assert Commands.get(running.id).state == "claimed"
    assert Commands.get(unrelated.id).state == "queued"
    assert Commands.get(later.id).state == "queued"
    assert Commands.claim(owner, allowed_kinds=set()) is None
    assert Commands.claim(owner, allowed_kinds={"start", "edit"}).id == unrelated.id


@pytest.mark.django_db(transaction=True)
async def test_blocked_admissions_are_bounded_and_cannot_starve_control(
    execution_guards,
):
    """Backpressure stays in durable storage while a reserved control lane drains."""
    admissions_ready, control_ready = asyncio.Event(), asyncio.Event()
    release_admissions, release_controls = asyncio.Event(), asyncio.Event()
    admissions = 0
    controls = 0
    max_admissions = 0
    max_controls = 0
    control_completions = []

    async def dispatch(kind, payload):
        nonlocal admissions, controls, max_admissions, max_controls
        if kind in {"start", "edit"}:
            admissions += 1
            max_admissions = max(max_admissions, admissions)
            if admissions == 2:
                admissions_ready.set()
            try:
                await release_admissions.wait()
            finally:
                admissions -= 1
        else:
            controls += 1
            max_controls = max(max_controls, controls)
            control_ready.set()
            try:
                await release_controls.wait()
                control_completions.append(kind)
            finally:
                controls -= 1
        return "completed"

    worker = worker_for(SimpleNamespace(), execution_guards)
    worker.max_admissions = 2
    worker.max_controls = 1
    worker.dispatcher.execute = AsyncMock(side_effect=dispatch)
    for kind in ["start"] * 8 + ["edit"] * 2 + ["abort", "permission", "question"]:
        await sync_to_async(Commands.enqueue)(kind, {"session_id": str(uuid.uuid4())})

    async def pending_admissions():
        return await sync_to_async(
            HarnessCommand.objects.filter(
                kind__in={"start", "edit"},
                state="queued",
            ).count
        )()

    async def wait_for(predicate):
        async def wait():
            while not predicate():
                await asyncio.sleep(0.001)

        await asyncio.wait_for(wait(), 3)

    await worker.start()
    try:
        await asyncio.wait_for(admissions_ready.wait(), 3)
        await asyncio.wait_for(control_ready.wait(), 3)
        assert await pending_admissions() == 8
        assert len(worker._commands) == 3
        assert (
            await sync_to_async(
                HarnessCommand.objects.filter(
                    kind__in={"permission", "question"},
                    state="queued",
                ).count
            )()
        ) == 2
        release_controls.set()
        await wait_for(lambda: len(control_completions) == 3)
        assert await pending_admissions() == 8
        assert max_admissions == 2
        assert max_controls == 1
        release_admissions.set()
        await wait_for(lambda: worker.dispatcher.execute.await_count == 13)
    finally:
        release_admissions.set()
        release_controls.set()
        await worker.stop()


@pytest.mark.django_db(transaction=True)
async def test_repeated_poller_cancellation_cannot_abandon_committing_claim(
    execution_guards,
):
    import threading

    entered, release = threading.Event(), threading.Event()

    class Storage(Commands):
        @classmethod
        def claim(cls, *args, **kwargs):
            entered.set()
            assert release.wait(3)
            return super().claim(*args, **kwargs)

    worker = worker_for(SimpleNamespace(), execution_guards)
    worker.repository = Storage
    worker.dispatcher.execute = AsyncMock(return_value="finished")
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})
    await worker.start()
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        worker._poller.cancel()
        await asyncio.sleep(0)
        worker._poller.cancel()
        release.set()
        await asyncio.wait_for(worker.stop(), 3)
        assert (await sync_to_async(Commands.get)(queued.id)).state == "completed"
    finally:
        release.set()
        await worker.stop()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("already_cancelling", [False, True])
@pytest.mark.parametrize("admission_kind", ["start", "edit"])
@pytest.mark.parametrize("control_kind", ["abort", "delete"])
async def test_control_joins_claimed_admission_before_it_can_enter_service(
    execution_guards, admission_kind, control_kind, already_cancelling
):
    """Session rehydration cannot resume an older start after an acknowledged stop."""
    loading, rolling_back = asyncio.Event(), asyncio.Event()
    stop_intent = asyncio.Event()
    finish_load, finish_rollback = asyncio.Event(), asyncio.Event()
    session_id = uuid.uuid4()
    session = SimpleNamespace(id=session_id)
    trace = []

    async def start_run(*args, **kwargs):
        trace.append("later_started")
        return SimpleNamespace(id=uuid.uuid4())

    async def control(*args):
        trace.append("controlled")
        return session

    service = SimpleNamespace(
        conversations=SimpleNamespace(get_session=Mock(return_value=session)),
        start_run=AsyncMock(side_effect=start_run),
        edit_user_message=AsyncMock(),
        abort_run=AsyncMock(side_effect=control),
        delete_session=AsyncMock(side_effect=control),
    )
    worker = worker_for(service, execution_guards)

    async def request_stop(_):
        trace.append("stop_intent")
        stop_intent.set()

    service.request_stop.side_effect = request_stop
    original_dispatch = worker.dispatcher.execute

    async def delayed_session_load(kind, payload):
        if kind == admission_kind and payload.get("prompt") == "older":
            loading.set()
            try:
                await finish_load.wait()
            finally:
                trace.append("rollback")
                rolling_back.set()
                await finish_rollback.wait()
        return await original_dispatch(kind, payload)

    worker.dispatcher.execute = AsyncMock(side_effect=delayed_session_load)
    older = await sync_to_async(Commands.enqueue)(
        admission_kind,
        {
            "session_id": str(session_id),
            "prompt": "older",
        },
    )
    claimed = await sync_to_async(Commands.claim)(worker.owner_id)
    worker._launch_command(claimed)
    older_task = next(iter(worker._commands))
    await asyncio.wait_for(loading.wait(), 3)
    if already_cancelling:
        older_task.cancel()
        await asyncio.wait_for(rolling_back.wait(), 3)
    stop = await sync_to_async(Commands.enqueue)(
        control_kind, {"session_id": str(session_id)}
    )
    claimed_stop = await sync_to_async(Commands.claim)(
        worker.owner_id, allowed_kinds={control_kind}
    )
    later = await sync_to_async(Commands.enqueue)(
        "start",
        {
            "session_id": str(session_id),
            "prompt": "later",
        },
    )
    assert (
        await sync_to_async(Commands.claim)(
            worker.owner_id, allowed_kinds={"start", "edit"}
        )
        is None
    )
    worker._launch_command(claimed_stop)
    control_task = next(
        task for task, row in worker._commands.items() if row.id == stop.id
    )
    try:
        await asyncio.wait_for(stop_intent.wait(), 3)
        await asyncio.wait_for(rolling_back.wait(), 3)
        before_control = (
            ["rollback", "stop_intent"]
            if already_cancelling
            else ["stop_intent", "rollback"]
        )
        assert trace == before_control
        assert older_task.cancelling() == 1
        service.abort_run.assert_not_awaited()
        service.delete_session.assert_not_awaited()
        # It stays queued while cleanup holds the root's explicit stop intent.
        assert (
            await sync_to_async(Commands.claim)(
                worker.owner_id, allowed_kinds={"start"}
            )
            is None
        )
        finish_rollback.set()
        await asyncio.wait_for(control_task, 3)
        assert trace == [*before_control, "controlled"]
        assert service.start_run.await_count == 0
        service.edit_user_message.assert_not_awaited()
        result = await sync_to_async(Commands.get)(older.id)
        assert (
            Commands.decode_result(result)["error"]["code"] == "execution_interrupted"
        )
        later_claim = await sync_to_async(Commands.claim)(
            worker.owner_id, allowed_kinds={"start"}
        )
        assert later_claim.id == later.id
        await worker._execute(later_claim)
        service.start_run.assert_awaited_once()
        assert trace[-1] == "later_started"
    finally:
        finish_load.set()
        finish_rollback.set()
        await worker.stop()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("control_kind", ["abort", "delete"])
async def test_control_settles_a_claimed_admission_cancelled_before_entry(
    execution_guards, control_kind
):
    session_id = uuid.uuid4()
    worker = worker_for(SimpleNamespace(), execution_guards)
    worker.dispatcher.execute = AsyncMock(return_value="controlled")
    older = await sync_to_async(Commands.enqueue)(
        "start", {"session_id": str(session_id)}
    )
    claimed = await sync_to_async(Commands.claim)(worker.owner_id)
    control = await sync_to_async(Commands.enqueue)(
        control_kind, {"session_id": str(session_id)}
    )
    claimed_control = await sync_to_async(Commands.claim)(
        worker.owner_id, allowed_kinds={control_kind}
    )
    worker._launch_command(claimed)
    # Await inline so the control acts before the newly created admission task
    # has had its first event-loop turn.
    await worker._execute(claimed_control)
    worker.dispatcher.execute.assert_awaited_once_with(
        control_kind, {"session_id": str(session_id)}
    )
    worker.service.request_stop.assert_awaited_once_with(session_id)
    result = await sync_to_async(Commands.get)(older.id)
    assert Commands.decode_result(result)["error"]["code"] == "execution_interrupted"
    assert (await sync_to_async(Commands.get)(control.id)).state == "completed"


@pytest.mark.django_db(transaction=True)
def test_later_start_waits_for_stop_without_blocking_other_sessions():
    session_id = uuid.uuid4()
    control = Commands.enqueue("abort", {"session_id": str(session_id)})
    later = Commands.enqueue("start", {"session_id": str(session_id)})
    unrelated = Commands.enqueue("start", {"session_id": str(uuid.uuid4())})
    owner = uuid.uuid4()
    assert Commands.claim(owner, allowed_kinds={"start"}).id == unrelated.id
    assert Commands.claim(owner, allowed_kinds={"start"}) is None
    assert Commands.claim(owner, allowed_kinds={"abort"}).id == control.id
    assert Commands.claim(owner, allowed_kinds={"start"}) is None
    Commands.complete(control.id, owner, {"ok": True})
    assert Commands.claim(owner, allowed_kinds={"start"}).id == later.id


@pytest.mark.django_db(transaction=True)
async def test_control_marks_registered_native_admission_as_explicit_user_stop(
    harness_workspace, execution_guards
):
    """Cancelling an admitted reply must retain the user's abort provenance."""
    from apps.harness.models.sessions import HarnessMessage

    busy = asyncio.Event()
    release_busy = asyncio.Event()
    provider = HeldProvider()

    async def emit(event, payload):
        if event == "harness.session_status" and payload.get("status") == "busy":
            busy.set()
            await release_busy.wait()

    service = HarnessService(provider_factory=lambda _: provider, emit=emit)
    session = await sync_to_async(create_session)(harness_workspace)
    worker = worker_for(service, execution_guards)
    await worker.start()
    try:
        await sync_to_async(Commands.enqueue)(
            "start",
            {
                "session_id": str(session.id),
                "prompt": "hello",
                "options": {"organization_id": str(session.organization_id)},
            },
        )
        await asyncio.wait_for(busy.wait(), 3)
        await asyncio.wait_for(provider.entered.wait(), 3)
        client = HarnessCommandClient(interval=0.001)
        await asyncio.wait_for(client.call("abort", {"session_id": session.id}), 3)
        assistant = await sync_to_async(HarnessMessage.objects.get)(
            session_id=session.id,
            role="assistant",
        )
        assert assistant.finish == "aborted"
        assert assistant.error == "aborted by user"
        assert not service.is_running(session.id)
    finally:
        release_busy.set()
        provider.release.set()
        await worker.stop()
