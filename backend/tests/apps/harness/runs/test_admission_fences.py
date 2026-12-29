"""Cancellation after commit must not hide persisted admission identities."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import fields, replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async
from structlog.testing import capture_logs

from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.run_fence import RunFence, RunOwnershipLostError
from apps.harness.runs.admission import RunAdmission, RunAdmissionPorts, StoredTurn
from apps.harness.runs.preparation import PreparedRun
from apps.harness.runs.state import RunRegistry
from common.exceptions import ConflictError, NotFoundError
from tests.apps.harness.support.commits import CommitBarrier
from tests.apps.harness.support.helpers import acreate_session, make_service


class _AdmissionWorld:
    """The collaborators of one admission, recording what it persists."""

    def __init__(self) -> None:
        self.registry = RunRegistry()
        self.session = HarnessSession(
            id=uuid.uuid4(),
            workspace_id=uuid.uuid4(),
            parent_id=None,
            status="idle",
            last_message_at=None,
            updated_at=None,
            reasoning_effort="",
        )
        self.rows: list[SimpleNamespace] = []
        self.hold = {"active": False}
        self.sidecar = SimpleNamespace(id=uuid.uuid4(), holder_tokens=["answer-holder"])
        self.owner = SimpleNamespace(
            fence=RunFence(uuid.uuid4(), uuid.uuid4()),
            finalize_turn=AsyncMock(return_value=True),
        )
        self.created = {"attempt": False}
        self.after_reservation: Callable[[], object] = Mock()
        self.messages = SimpleNamespace(
            create=Mock(side_effect=self._create),
            count_for_session=Mock(return_value=1),
            list_for_session=Mock(return_value=[]),
            complete=Mock(),
            dismiss_prior_notices=Mock(),
            discard_edit_run=Mock(),
        )
        self.providers = SimpleNamespace(
            admit=Mock(side_effect=self._admit),
            finish_once=Mock(side_effect=self._finish_once),
        )
        self.run_service = SimpleNamespace(
            create_attempt=Mock(side_effect=self._create_attempt)
        )
        self.prepared = PreparedRun(
            session=self.session,
            prompt="prompt",
            org_id=uuid.uuid4(),
            workspace_id=str(self.session.workspace_id),
            run_user_id=42,
            scheduled=False,
            account_ids={},
            max_depth=3,
            depth=0,
            edit_message_id=None,
            client_message_ids=[],
            key=str(self.session.id),
            engine_id="native",
            inherited_context={},
            skills=NO_MESSAGE_SKILLS,
            edit_model="",
            edit_effort="",
            resolved_model="model",
            resolved_provider="provider",
        )
        self.preparation = Mock(prepare=AsyncMock(return_value=self.prepared))
        self.ports = RunAdmissionPorts(**self._dependencies())
        self.admission = RunAdmission(self.ports, self.preparation)

    def _dependencies(self) -> dict[str, Any]:
        dependencies: dict[str, Any] = {
            field.name: Mock() for field in fields(RunAdmissionPorts)
        }
        dependencies.update(
            run_registry=self.registry,
            messages=self.messages,
            provider_turn_service=self.providers,
            reserve_run=Mock(side_effect=self._reserve),
            sessions=SimpleNamespace(clear_summary=Mock()),
            history=SimpleNamespace(build=AsyncMock(return_value=[])),
            run_service_for_engine=lambda: self.run_service,
            user_abort_requested=Mock(return_value=False),
            tree_for=Mock(return_value=None),
            commit_message_edit=AsyncMock(),
        )
        return dependencies

    def _create(self, **values: object) -> SimpleNamespace:
        row = SimpleNamespace(id=uuid.uuid4(), **values)
        self.rows.append(row)
        return row

    def _admit(self, **kwargs: object) -> SimpleNamespace:
        self.hold["active"] = True
        return self.sidecar

    def _finish_once(self, turn_id: uuid.UUID, token: str) -> None:
        assert turn_id == self.sidecar.id
        assert token == "answer-holder"
        self.hold["active"] = False

    def _create_attempt(self, **kwargs: object) -> SimpleNamespace:
        self.created["attempt"] = True
        return self.owner

    def _reserve(
        self,
        session: HarnessSession,
        persist: Callable[[], StoredTurn],
        *,
        scheduled: bool,
    ) -> StoredTurn:
        stored = persist()
        self.after_reservation()
        return stored


@pytest.fixture
async def admission_fixture():
    return _AdmissionWorld()


async def cancel_during_committed_write(admission, session, barrier):
    caller = asyncio.create_task(admission.start(session, "prompt"))
    try:
        assert await asyncio.to_thread(barrier.committed.wait, 5)
        caller.cancel()
        await asyncio.sleep(0)
        assert not caller.done()
        barrier.release.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
    finally:
        barrier.release.set()
        await asyncio.gather(caller, return_exceptions=True)


async def test_sidecar_identity_is_captured_and_hold_released_after_cancellation(
    admission_fixture,
):
    data = admission_fixture
    barrier = CommitBarrier()
    original = data.providers.admit.side_effect

    def write(**kwargs):
        result = original(**kwargs)
        barrier.wait_after_commit()
        return result

    data.providers.admit.side_effect = write
    await cancel_during_committed_write(data.admission, data.session, barrier)
    data.providers.finish_once.assert_called_once_with(data.sidecar.id, "answer-holder")
    assert not data.hold["active"]
    assert data.session.status == "idle"
    assert data.registry.get(str(data.session.id)) is None
    data.owner.finalize_turn.assert_awaited_once()


@pytest.mark.parametrize("engine_id", ["native", "codex"])
async def test_a_reserved_run_is_captured_and_ended_after_cancellation(
    admission_fixture, engine_id
):
    """The reservation is committed: only this admission knows whose run it is."""
    data = admission_fixture
    barrier = CommitBarrier()
    data.preparation.prepare.return_value = replace(data.prepared, engine_id=engine_id)
    data.after_reservation = barrier.wait_after_commit
    await cancel_during_committed_write(data.admission, data.session, barrier)
    assert data.created["attempt"]
    data.owner.finalize_turn.assert_awaited_once()
    outcome = data.owner.finalize_turn.await_args.kwargs
    assert (outcome["status"], outcome["finish"]) == ("error", "error")
    assert data.session.status == "idle"
    assert data.registry.get(str(data.session.id)) is None


async def test_a_rollback_after_the_run_was_taken_over_only_forgets_it(
    admission_fixture,
):
    data = admission_fixture
    data.providers.admit.side_effect = RunOwnershipLostError
    data.owner.finalize_turn.side_effect = RunOwnershipLostError
    with pytest.raises(RunOwnershipLostError):
        await data.admission.start(data.session, "prompt")
    assert data.session.status == "busy"
    assert data.registry.get(str(data.session.id)) is None


async def test_edit_rollback_discards_the_committed_shells(admission_fixture):
    data = admission_fixture
    barrier = CommitBarrier()
    edit_id = uuid.uuid4()
    data.preparation.prepare.return_value = replace(
        data.prepared, edit_message_id=edit_id
    )
    data.messages.list_for_session.return_value = [SimpleNamespace(id=edit_id)]
    data.after_reservation = barrier.wait_after_commit
    await cancel_during_committed_write(data.admission, data.session, barrier)
    data.messages.discard_edit_run.assert_called_once_with(
        data.session.id,
        message_ids=[row.id for row in data.rows],
        last_message_at=None,
        updated_at=None,
    )
    assert [row.role for row in data.rows] == ["user", "assistant"]
    assert data.session.status == "idle"
    assert data.registry.get(str(data.session.id)) is None


async def test_an_edit_whose_run_was_taken_over_meanwhile_only_forgets_it(
    admission_fixture,
):
    data = admission_fixture
    edit_id = uuid.uuid4()
    data.preparation.prepare.return_value = replace(
        data.prepared, edit_message_id=edit_id
    )
    data.messages.list_for_session.return_value = [SimpleNamespace(id=edit_id)]
    data.ports.commit_message_edit.side_effect = RunOwnershipLostError
    data.messages.discard_edit_run.side_effect = RunOwnershipLostError
    with capture_logs() as logs, pytest.raises(RunOwnershipLostError):
        await data.admission.start(data.session, "prompt")
    assert "harness_run_ownership_lost" in [log["event"] for log in logs]
    assert data.registry.get(str(data.session.id)) is None


async def test_an_edit_of_a_message_that_is_gone_reserves_nothing(admission_fixture):
    data = admission_fixture
    data.preparation.prepare.return_value = replace(
        data.prepared, edit_message_id=uuid.uuid4()
    )
    with pytest.raises(NotFoundError):
        await data.admission.start(data.session, "prompt")
    assert not data.created["attempt"]
    assert data.registry.get(str(data.session.id)) is None


async def test_a_run_that_began_outlives_the_failure_to_announce_it(admission_fixture):
    data = admission_fixture
    data.admission = RunAdmission(
        replace(
            data.ports,
            emit_frontend=AsyncMock(side_effect=ConnectionError("no broker")),
        ),
        data.preparation,
    )
    with capture_logs() as logs:
        assistant = await data.admission.start(data.session, "prompt")
    assert assistant is data.rows[1]
    assert "harness_run_admitted_with_caller_error" in [log["event"] for log in logs]
    data.owner.finalize_turn.assert_not_awaited()
    assert data.hold["active"]


@pytest.mark.django_db(transaction=True)
async def test_an_admission_that_cannot_own_its_run_leaves_no_trace(
    harness_workspace,
):
    """Busy session, messages and run are stored together or not at all."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace)
    # This worker was declared dead: it may not create runs any more.
    service.run_service_for_engine().worker_id = uuid.uuid4()
    with pytest.raises(ConflictError, match="replaced"):
        await service.start_run(
            session,
            "hello",
            StartRunOptions(organization_id=harness_workspace.organization_id),
        )
    stored = await HarnessSession.objects.aget(id=session.id)
    assert stored.status == "idle"
    assert not await HarnessMessage.objects.aexists()
    assert not await HarnessRun.objects.aexists()
    assert not service.is_running(session.id)


async def test_committed_edit_is_not_rolled_back_as_an_uncommitted_replacement(
    admission_fixture,
):
    data = admission_fixture
    barrier = CommitBarrier()
    edit_id = uuid.uuid4()
    data.preparation.prepare.return_value = replace(
        data.prepared, edit_message_id=edit_id
    )
    data.messages.list_for_session.return_value = [SimpleNamespace(id=edit_id)]

    def commit(*args, **kwargs):
        barrier.wait_after_commit()

    async def edit(*args, **kwargs):
        await sync_to_async(commit)(*args, **kwargs)

    data.admission = RunAdmission(
        replace(data.ports, commit_message_edit=edit),
        data.preparation,
    )
    await cancel_during_committed_write(data.admission, data.session, barrier)
    data.messages.discard_edit_run.assert_not_called()
    assert data.session.status == "idle"
    assert not data.hold["active"]
