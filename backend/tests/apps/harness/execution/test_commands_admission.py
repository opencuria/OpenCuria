"""Control commands against queued, claimed and registered run admissions."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.harness.contracts.commands import CommandResult
from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.execution.worker import ExecutionWorker
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import HarnessCommand
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.services import HarnessService
from tests.apps.harness.execution.commands_fixtures import (
    HeldProvider,
    claim,
    failure_code,
    service_double,
    worker_for,
)
from tests.apps.harness.support.helpers import create_session, poll_until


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
        @override
        def complete(
            command_id: uuid.UUID, owner_id: uuid.UUID, result: CommandResult
        ) -> bool:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError("temporary storage outage")
            return Commands.complete(command_id, owner_id, result)

    worker = worker_for(service_double(), execution_guards)
    worker.repository = Storage
    worker.interval = interval
    execute = AsyncMock(return_value="effect already succeeded")
    worker.dispatcher.execute = execute
    session_id = uuid.uuid4()
    queued = await sync_to_async(Commands.enqueue)(
        "start", {"session_id": str(session_id), "prompt": "hello"}
    )
    claimed = await sync_to_async(claim)(worker.owner_id)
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
            claimed_control = await sync_to_async(claim)(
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
        assert execute.await_count == (1 if control_kind is None else 2)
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
    assert claim(owner).id == running.id
    earlier = [
        Commands.enqueue(name, {"session_id": str(session_id)})
        for name in ("start", "edit")
    ]
    unrelated = Commands.enqueue("start", {"session_id": str(other_session)})
    control = Commands.enqueue(kind, {"session_id": str(session_id)})
    later = Commands.enqueue("start", {"session_id": str(session_id)})
    assert claim(owner, allowed_kinds={kind}).id == control.id
    for row in earlier:
        result = Commands.get(row.id)
        assert result.state == "completed"
        assert failure_code(result) == "execution_superseded"
    assert Commands.get(running.id).state == "claimed"
    assert Commands.get(unrelated.id).state == "queued"
    assert Commands.get(later.id).state == "queued"
    assert Commands.claim(owner, allowed_kinds=set()) is None
    assert claim(owner, allowed_kinds={"start", "edit"}).id == unrelated.id


class _Lanes:
    """Dispatch double counting concurrent admissions and controls."""

    def __init__(self) -> None:
        self.admissions_ready = asyncio.Event()
        self.control_ready = asyncio.Event()
        self.release_admissions = asyncio.Event()
        self.release_controls = asyncio.Event()
        self.admissions = 0
        self.controls = 0
        self.max_admissions = 0
        self.max_controls = 0
        self.control_completions: list[str] = []

    async def dispatch(self, kind: str, payload: object) -> str:
        if kind in {"start", "edit"}:
            await self._admit()
        else:
            await self._control(kind)
        return "completed"

    async def _admit(self) -> None:
        self.admissions += 1
        self.max_admissions = max(self.max_admissions, self.admissions)
        if self.admissions == 2:
            self.admissions_ready.set()
        try:
            await self.release_admissions.wait()
        finally:
            self.admissions -= 1

    async def _control(self, kind: str) -> None:
        self.controls += 1
        self.max_controls = max(self.max_controls, self.controls)
        self.control_ready.set()
        try:
            await self.release_controls.wait()
            self.control_completions.append(kind)
        finally:
            self.controls -= 1

    def release(self) -> None:
        self.release_admissions.set()
        self.release_controls.set()


async def _queued(kinds: set[str]) -> int:
    return await sync_to_async(
        HarnessCommand.objects.filter(kind__in=kinds, state="queued").count
    )()


@pytest.mark.django_db(transaction=True)
async def test_blocked_admissions_are_bounded_and_cannot_starve_control(
    execution_guards,
):
    """Backpressure stays in durable storage while a reserved control lane drains."""
    lanes = _Lanes()
    worker = worker_for(service_double(), execution_guards)
    worker.max_admissions = 2
    worker.max_controls = 1
    execute = AsyncMock(side_effect=lanes.dispatch)
    worker.dispatcher.execute = execute
    for kind in ["start"] * 8 + ["edit"] * 2 + ["abort", "permission", "question"]:
        await sync_to_async(Commands.enqueue)(kind, {"session_id": str(uuid.uuid4())})
    await worker.start()
    try:
        await asyncio.wait_for(lanes.admissions_ready.wait(), 3)
        await asyncio.wait_for(lanes.control_ready.wait(), 3)
        assert await _queued({"start", "edit"}) == 8
        assert len(worker._commands) == 3
        assert await _queued({"permission", "question"}) == 2
        lanes.release_controls.set()
        await poll_until(lambda: len(lanes.control_completions) == 3)
        assert await _queued({"start", "edit"}) == 8
        assert lanes.max_admissions == 2
        assert lanes.max_controls == 1
        lanes.release_admissions.set()
        await poll_until(lambda: execute.await_count == 13)
    finally:
        lanes.release()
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

    worker = worker_for(service_double(), execution_guards)
    worker.repository = Storage
    worker.dispatcher.execute = AsyncMock(return_value="finished")
    queued = await sync_to_async(Commands.enqueue)("start", {"prompt": "hello"})

    def cancel_poller() -> None:
        assert worker._poller is not None
        worker._poller.cancel()

    await worker.start()
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        cancel_poller()
        await asyncio.sleep(0)
        cancel_poller()
        release.set()
        await asyncio.wait_for(worker.stop(), 3)
        assert (await sync_to_async(Commands.get)(queued.id)).state == "completed"
    finally:
        release.set()
        await worker.stop()


class _StopRace:
    """A claimed admission blocked in its session load and the stop joining it."""

    def __init__(self, admission_kind: str) -> None:
        self.admission_kind = admission_kind
        self.loading, self.rolling_back = asyncio.Event(), asyncio.Event()
        self.stop_intent = asyncio.Event()
        self.finish_load, self.finish_rollback = asyncio.Event(), asyncio.Event()
        self.session = SimpleNamespace(id=uuid.uuid4())
        self.trace: list[str] = []
        self.start_run = AsyncMock(side_effect=self._start_run)
        self.edit_user_message = AsyncMock()
        self.abort_run = AsyncMock(side_effect=self._control)
        self.delete_session = AsyncMock(side_effect=self._control)
        self.service = service_double(
            conversations=SimpleNamespace(get_session=Mock(return_value=self.session)),
            start_run=self.start_run,
            edit_user_message=self.edit_user_message,
            abort_run=self.abort_run,
            delete_session=self.delete_session,
            request_stop=AsyncMock(side_effect=self._request_stop),
        )

    @property
    def session_id(self) -> str:
        return str(self.session.id)

    async def _start_run(self, *args: object, **kwargs: object) -> SimpleNamespace:
        self.trace.append("later_started")
        return SimpleNamespace(id=uuid.uuid4())

    async def _control(self, *args: object) -> SimpleNamespace:
        self.trace.append("controlled")
        return self.session

    async def _request_stop(self, _session_id: object) -> None:
        self.trace.append("stop_intent")
        self.stop_intent.set()

    def delay_session_load(self, worker: ExecutionWorker) -> None:
        """Hold the older admission in its session load, then in its rollback."""
        original = worker.dispatcher.execute

        async def delayed(kind: str, payload: JsonObject) -> object:
            if kind == self.admission_kind and payload.get("prompt") == "older":
                self.loading.set()
                try:
                    await self.finish_load.wait()
                finally:
                    self.trace.append("rollback")
                    self.rolling_back.set()
                    await self.finish_rollback.wait()
            return await original(kind, payload)

        worker.dispatcher.execute = AsyncMock(side_effect=delayed)

    def release(self) -> None:
        self.finish_load.set()
        self.finish_rollback.set()


async def _enqueue(
    kind: str, session_id: str, prompt: str | None = None
) -> HarnessCommand:
    payload: JsonObject = {"session_id": session_id}
    if prompt is not None:
        payload["prompt"] = prompt
    return await sync_to_async(Commands.enqueue)(kind, payload)


async def _claim_none(worker: ExecutionWorker, kinds: set[str]) -> bool:
    row = await sync_to_async(Commands.claim)(worker.owner_id, allowed_kinds=kinds)
    return row is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("already_cancelling", [False, True])
@pytest.mark.parametrize("admission_kind", ["start", "edit"])
@pytest.mark.parametrize("control_kind", ["abort", "delete"])
async def test_control_joins_claimed_admission_before_it_can_enter_service(
    execution_guards, admission_kind, control_kind, already_cancelling
):
    """Session rehydration cannot resume an older start after an acknowledged stop."""
    race = _StopRace(admission_kind)
    worker = worker_for(race.service, execution_guards)
    race.delay_session_load(worker)
    older = await _enqueue(admission_kind, race.session_id, "older")
    worker._launch_command(await sync_to_async(claim)(worker.owner_id))
    older_task = next(iter(worker._commands))
    await asyncio.wait_for(race.loading.wait(), 3)
    if already_cancelling:
        older_task.cancel()
        await asyncio.wait_for(race.rolling_back.wait(), 3)
    stop = await _enqueue(control_kind, race.session_id)
    claimed_stop = await sync_to_async(claim)(
        worker.owner_id, allowed_kinds={control_kind}
    )
    later = await _enqueue("start", race.session_id, "later")
    assert await _claim_none(worker, {"start", "edit"})
    worker._launch_command(claimed_stop)
    control_task = next(
        task for task, row in worker._commands.items() if row.id == stop.id
    )
    try:
        await asyncio.wait_for(race.stop_intent.wait(), 3)
        await asyncio.wait_for(race.rolling_back.wait(), 3)
        before_control = (
            ["rollback", "stop_intent"]
            if already_cancelling
            else ["stop_intent", "rollback"]
        )
        assert race.trace == before_control
        assert older_task.cancelling() == 1
        race.abort_run.assert_not_awaited()
        race.delete_session.assert_not_awaited()
        # It stays queued while cleanup holds the root's explicit stop intent.
        assert await _claim_none(worker, {"start"})
        race.finish_rollback.set()
        await asyncio.wait_for(control_task, 3)
        assert race.trace == [*before_control, "controlled"]
        assert race.start_run.await_count == 0
        race.edit_user_message.assert_not_awaited()
        assert failure_code(await sync_to_async(Commands.get)(older.id)) == (
            "execution_interrupted"
        )
        later_claim = await sync_to_async(claim)(
            worker.owner_id, allowed_kinds={"start"}
        )
        assert later_claim.id == later.id
        await worker._execute(later_claim)
        race.start_run.assert_awaited_once()
        assert race.trace[-1] == "later_started"
    finally:
        race.release()
        await worker.stop()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("control_kind", ["abort", "delete"])
async def test_control_settles_a_claimed_admission_cancelled_before_entry(
    execution_guards, control_kind
):
    session_id = uuid.uuid4()
    request_stop = AsyncMock()
    worker = worker_for(service_double(request_stop=request_stop), execution_guards)
    execute = AsyncMock(return_value="controlled")
    worker.dispatcher.execute = execute
    older = await _enqueue("start", str(session_id))
    claimed = await sync_to_async(claim)(worker.owner_id)
    control = await _enqueue(control_kind, str(session_id))
    claimed_control = await sync_to_async(claim)(
        worker.owner_id, allowed_kinds={control_kind}
    )
    worker._launch_command(claimed)
    # Await inline so the control acts before the newly created admission task
    # has had its first event-loop turn.
    await worker._execute(claimed_control)
    execute.assert_awaited_once_with(control_kind, {"session_id": str(session_id)})
    request_stop.assert_awaited_once_with(session_id)
    result = await sync_to_async(Commands.get)(older.id)
    assert failure_code(result) == "execution_interrupted"
    assert (await sync_to_async(Commands.get)(control.id)).state == "completed"


@pytest.mark.django_db(transaction=True)
def test_later_start_waits_for_stop_without_blocking_other_sessions():
    session_id = uuid.uuid4()
    control = Commands.enqueue("abort", {"session_id": str(session_id)})
    later = Commands.enqueue("start", {"session_id": str(session_id)})
    unrelated = Commands.enqueue("start", {"session_id": str(uuid.uuid4())})
    owner = uuid.uuid4()
    assert claim(owner, allowed_kinds={"start"}).id == unrelated.id
    assert Commands.claim(owner, allowed_kinds={"start"}) is None
    assert claim(owner, allowed_kinds={"abort"}).id == control.id
    assert Commands.claim(owner, allowed_kinds={"start"}) is None
    Commands.complete(control.id, owner, {"ok": True, "value": None})
    assert claim(owner, allowed_kinds={"start"}).id == later.id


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
