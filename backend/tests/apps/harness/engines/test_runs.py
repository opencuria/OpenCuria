"""Durable run ownership, recovery and fencing tests."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async
from django.db import OperationalError
from django.utils import timezone

from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.runs import HarnessRunService, RunOwnership
from apps.harness.models.engine_runs import HarnessRunStatus
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessMessageRole,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.permissions.models import PermissionRequest
from apps.harness.providers.base import LLMMessage
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.engine_transcripts import HarnessEngineRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.plugins.services.skill_documents import SkillPackage
from common.database_outages import outlast_outage
from common.exceptions import ConflictError
from tests.apps.accounts.factories import create_user
from tests.apps.harness.execution.commands_fixtures import move, present
from tests.apps.harness.support.fakes import FakeAccessor

pytestmark = pytest.mark.django_db(transaction=True)

#: What a worker asks the repository about a run it drives.
_OWNER_CALLS = (
    "start_if_owner",
    "owns",
    "is_current_owner",
    "set_identity_if_owner",
    "begin_close_if_owner",
    "is_owner_for_finalization",
    "finish_if_owner",
)


def _make_attempt(harness_workspace, *, user=None, harness_id="claude", worker=None):
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
    )
    session.harness_id = harness_id
    session.status = HarnessSessionStatus.BUSY
    session.save(update_fields=["harness_id", "status"])
    assistant = HarnessMessageRepository.create(
        session_id=session.id,
        role=HarnessMessageRole.ASSISTANT,
        model="sonnet",
    )
    assistant.harness_id = harness_id
    assistant.save(update_fields=["harness_id"])
    owner = HarnessRunService().create_attempt(
        session_id=session.id,
        assistant_message_id=assistant.id,
        user_id=user.id if user else None,
        harness_id=harness_id,
    )
    HarnessRunRepository.model.objects.filter(id=owner.run_id).update(worker_id=worker)
    return session, assistant, owner


def test_attempt_persists_owner_association_and_deletion_cascades(harness_workspace):
    user = create_user(
        email=f"run-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    session, assistant, owner = _make_attempt(harness_workspace, user=user)
    row = HarnessRunRepository.get_by_id(owner.run_id)

    assert row is not None
    assert row.session_id == session.id
    assert row.assistant_message_id == assistant.id
    assert row.organization_id == session.organization_id
    assert row.initiated_by_id == user.id
    assert row.harness_id == "claude"
    assert row.status == HarnessRunStatus.STARTING
    assert row.owner_token == owner.owner_token
    assert row.lease_id is None
    assert row.lease_epoch == ""
    assert row.error == ""

    user.delete()
    row.refresh_from_db()
    assert row.initiated_by_id is None

    session.delete()
    assert not HarnessRunRepository.model.objects.filter(id=owner.run_id).exists()


def test_attempt_rejects_mismatched_or_foreign_turns(harness_workspace):
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
    )
    assistant = HarnessMessageRepository.create(
        session_id=session.id, role=HarnessMessageRole.ASSISTANT
    )
    session.harness_id = "claude"
    session.save(update_fields=["harness_id"])
    with pytest.raises(ValueError, match="engine"):
        HarnessRunRepository.create_attempt(
            session_id=session.id,
            assistant_message_id=assistant.id,
            harness_id="claude",
        )

    assistant.harness_id = "claude"
    assistant.save(update_fields=["harness_id"])
    other = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
    )
    other.harness_id = "claude"
    other.save(update_fields=["harness_id"])
    with pytest.raises(ValueError, match="belong to the session"):
        HarnessRunRepository.create_attempt(
            session_id=other.id,
            assistant_message_id=assistant.id,
            harness_id="claude",
        )


def test_one_unresolved_attempt_per_session_and_fresh_owner_token(harness_workspace):
    session, assistant, first_owner = _make_attempt(harness_workspace)
    with pytest.raises(ConflictError):
        HarnessRunService().create_attempt(
            session_id=session.id,
            assistant_message_id=assistant.id,
            harness_id="claude",
        )

    assert HarnessEngineRepository.finalize_owned_turn(
        first_owner.run_id,
        first_owner.owner_token,
        status=HarnessRunStatus.COMPLETED,
        finish="stop",
    )
    new_assistant = HarnessMessageRepository.create(
        session_id=session.id, role=HarnessMessageRole.ASSISTANT
    )
    new_assistant.harness_id = "claude"
    new_assistant.save(update_fields=["harness_id"])
    second = HarnessRunService().create_attempt(
        session_id=session.id,
        assistant_message_id=new_assistant.id,
        harness_id="claude",
    )
    assert second.owner_token != first_owner.owner_token


def test_fencing_blocks_missing_rows_stale_workers_and_terminal_mutations(
    harness_workspace,
):
    session, _assistant, owner = _make_attempt(harness_workspace)
    assert HarnessRunRepository.start_if_owner(owner.run_id, owner.owner_token)
    lease_id, epoch = uuid.uuid4(), "epoch-7"
    assert HarnessRunRepository.set_identity_if_owner(
        owner.run_id,
        owner.owner_token,
        lease_id=lease_id,
        lease_epoch=epoch,
    )
    assert not HarnessRunRepository.set_identity_if_owner(
        owner.run_id,
        owner.owner_token,
        lease_id=uuid.uuid4(),
        lease_epoch=epoch,
    )
    assert HarnessRunRepository.owns(owner.run_id, owner.owner_token)

    # Simulate ownership being fenced by a replacement/recovery token.
    HarnessRunRepository.model.objects.filter(id=owner.run_id).update(
        owner_token=uuid.uuid4()
    )
    assert not HarnessRunRepository.owns(owner.run_id, owner.owner_token)
    assert not HarnessRunRepository.set_identity_if_owner(
        owner.run_id,
        owner.owner_token,
        lease_id=uuid.uuid4(),
        lease_epoch=epoch,
    )
    assert not HarnessEngineRepository.finalize_owned_turn(
        owner.run_id,
        owner.owner_token,
        status=HarnessRunStatus.COMPLETED,
        finish="stop",
    )
    assert not HarnessRunRepository.owns(uuid.uuid4(), uuid.uuid4())
    session.refresh_from_db()
    assert session.status == HarnessSessionStatus.BUSY


class _FakeAccessor:
    def __init__(self, *, result=None, fail=False):
        self.calls = []
        self.result = result or {"ok": True, "lease_state": "released"}
        self.fail = fail

    async def desktop_action(self, action, args):
        self.calls.append((action, args))
        if self.fail:
            raise RuntimeError("offline")
        return self.result


async def test_recent_attempt_is_busy_and_stale_attempt_requires_confirmed_release(
    harness_workspace,
):
    session, assistant, owner = _make_attempt(harness_workspace)
    service = HarnessRunService(heartbeat_grace=timedelta(seconds=1))

    with pytest.raises(ConflictError, match="active run"):
        await service.prepare_session(session.id)

    stale = timezone.now() - timedelta(minutes=10)
    HarnessRunRepository.model.objects.filter(id=owner.run_id).update(
        heartbeat_at=stale,
        lease_id=uuid.uuid4(),
        lease_epoch="runner-epoch",
    )
    inaccessible = _FakeAccessor(fail=True)
    with pytest.raises(ConflictError, match="cleanup is pending"):
        await service.prepare_session(session.id, inaccessible)
    row = HarnessRunRepository.get_by_id(owner.run_id)
    assert row is not None
    assert row.status == HarnessRunStatus.CLOSING
    assert HarnessMessage.objects.get(id=assistant.id).completed_at is None

    unconfirmed = _FakeAccessor(result={"ok": False, "lease_state": "closing"})
    with pytest.raises(ConflictError, match="cleanup is pending"):
        await service.prepare_session(session.id, unconfirmed)
    assert unconfirmed.calls[0][0] == "release"

    confirmed = _FakeAccessor()
    assert await service.prepare_session(session.id, confirmed)
    row.refresh_from_db()
    assistant.refresh_from_db()
    session.refresh_from_db()
    assert row.status == HarnessRunStatus.INTERRUPTED
    assert assistant.finish == "aborted"
    assert assistant.error == "Run interrupted after worker ownership expired."
    assert assistant.completed_at is not None
    assert session.status == HarnessSessionStatus.IDLE
    assert confirmed.calls[0][1] == {
        "lease_id": str(row.lease_id),
        "epoch": "runner-epoch",
        "kind": "agent",
        "owner_id": str(session.id),
        "revision": 1,
    }


async def test_stale_attempt_without_identity_is_safe_to_interrupt(harness_workspace):
    session, assistant, owner = _make_attempt(harness_workspace)
    HarnessRunRepository.model.objects.filter(id=owner.run_id).update(
        heartbeat_at=timezone.now() - timedelta(minutes=10)
    )
    assert await HarnessRunService().prepare_session(session.id)
    row = HarnessRunRepository.get_by_id(owner.run_id)
    assistant.refresh_from_db()
    assert row is not None
    assert row.status == HarnessRunStatus.INTERRUPTED
    assert assistant.error == "Run interrupted after worker ownership expired."


async def test_an_offline_runner_holds_up_only_the_runs_it_has(
    harness_workspace,
):
    offline, _, offline_owner = _make_attempt(harness_workspace)
    unbound, assistant, unbound_owner = _make_attempt(harness_workspace)
    HarnessRunRepository.model.objects.filter(
        id__in=[offline_owner.run_id, unbound_owner.run_id]
    ).update(heartbeat_at=timezone.now() - timedelta(minutes=10))
    HarnessRunRepository.model.objects.filter(id=offline_owner.run_id).update(
        lease_id=uuid.uuid4(), lease_epoch="offline-epoch"
    )
    fields = {
        "organization_id": unbound.organization_id,
        "session_id": unbound.id,
        "message_id": assistant.id,
    }
    permission = PermissionRequest.objects.create(**fields, tool="exec", pattern="*")
    question = QuestionRequest.objects.create(**fields, questions=[])
    snapshot = ProviderTurn.objects.create(
        assistant_message=assistant,
        organization_id=unbound.organization_id,
        holder_tokens=["lost-holder"],
        monitor_required=True,
    )
    accessor_factory = AsyncMock(side_effect=RuntimeError("runner offline"))
    notify = AsyncMock()
    service = HarnessRunService()
    assert (
        await service.recover_all(
            await service.list_overdue(), accessor_factory, on_recovered=notify
        )
        == 1
    )
    notify.assert_awaited_once_with(unbound_owner.run_id)
    accessor_factory.assert_awaited_once_with(offline.id)
    assert HarnessRunRepository.get_open_for_session(offline.id) is not None
    assert HarnessRunRepository.get_open_for_session(unbound.id) is None
    for request in (permission, question):
        request.refresh_from_db()
        assert request.status == "rejected"
        assert request.resolved_at is not None
    snapshot.refresh_from_db()
    assert not snapshot.active
    assert snapshot.holder_tokens == []
    assert not snapshot.monitor_required


async def test_an_owner_that_cleans_up_keeps_its_time_to_finish(harness_workspace):
    session, _assistant, owner = _make_attempt(harness_workspace, worker=present())
    assert await owner.begin_close()
    service = HarnessRunService()
    assert await service.list_overdue() == []
    assert await service.list_ownerless() == []
    with pytest.raises(ConflictError, match="active run"):
        await service.prepare_session(session.id)
    assert await owner.still_owned()


async def test_a_run_whose_owner_lives_is_not_recovered_from_an_old_look(
    harness_workspace,
):
    """It was listed as overdue, then its worker renewed it."""
    _session, assistant, owner = _make_attempt(harness_workspace)
    HarnessRunRepository.model.objects.filter(id=owner.run_id).update(
        heartbeat_at=timezone.now() - timedelta(minutes=10)
    )
    service = HarnessRunService()
    listed = await service.list_overdue()
    await HarnessRunRepository.model.objects.aupdate(heartbeat_at=timezone.now())
    notify = AsyncMock()
    assert await service.recover_all(listed, AsyncMock(), on_recovered=notify) == 0
    notify.assert_not_awaited()
    assistant.refresh_from_db()
    assert assistant.completed_at is None
    assert await owner.still_owned()


async def test_a_failed_notification_keeps_no_other_run_from_recovery(
    harness_workspace,
):
    for _ in range(2):
        _make_attempt(harness_workspace, worker=uuid.uuid4())
    service = HarnessRunService()
    rows = await service.list_ownerless()
    notify = AsyncMock(side_effect=RuntimeError("no socket"))
    assert await service.recover_all(rows, AsyncMock(), on_recovered=notify) == 2
    assert notify.await_count == 2


async def test_an_owner_is_answered_although_the_database_restarts(
    harness_workspace, monkeypatch
) -> None:
    monkeypatch.setattr(
        outlast_outage, "__kwdefaults__", {"seconds": 5.0, "interval": 0.001}
    )
    _session, _assistant, owner = await sync_to_async(_make_attempt)(harness_workspace)

    class Restarting(HarnessRunRepository):
        """Loses the answer of the first call of each kind, not its effect."""

    lost: set[str] = set()

    def losing(name: str) -> Callable[..., bool]:
        def call(*arguments: Any, **options: Any) -> bool:
            result: bool = getattr(HarnessRunRepository, name)(*arguments, **options)
            if name not in lost:
                lost.add(name)
                raise OperationalError("server closed the connection unexpectedly")
            return result

        return call

    for name in _OWNER_CALLS:
        monkeypatch.setattr(Restarting, name, staticmethod(losing(name)))
    owner.repository = Restarting

    assert await owner.start()
    assert await owner.still_owned()
    assert await owner.is_current_owner()
    assert await owner.bind_runner_lease(str(uuid.uuid4()), "epoch")
    assert await owner.begin_close()
    assert await owner.is_owner_for_finalization()
    assert await owner.finish()
    assert lost == set(_OWNER_CALLS)
    assert not owner.lost


async def test_an_owner_learns_that_its_run_was_taken_over(harness_workspace):
    session, _assistant, owner = _make_attempt(harness_workspace, worker=present())
    assert await owner.start()
    assert await owner.still_owned()
    assert not owner.lost
    move(HarnessRunRepository.model.objects.get(id=owner.run_id), present())
    assert not await owner.is_current_owner()
    assert not await owner.is_owner_for_finalization()
    assert not await owner.begin_close()
    assert not await owner.finish()
    assert owner.lost
    assert owner.fence.lost
    session.refresh_from_db()
    assert session.status == HarnessSessionStatus.BUSY


def test_finalize_turn_persists_cost_baseline_with_session_cost(harness_workspace):
    session, _assistant, owner = _make_attempt(harness_workspace)
    session.engine_state = {"harness_id": "claude", "cli_total_cost_usd": 1.0}
    session.cost = 1.0
    session.save(update_fields=["engine_state", "cost"])
    assert HarnessRunRepository.start_if_owner(owner.run_id, owner.owner_token)

    assert HarnessEngineRepository.finalize_owned_turn(
        owner.run_id,
        owner.owner_token,
        status=HarnessRunStatus.COMPLETED,
        finish="stop",
        session_usage={"prompt": 10, "completion": 5, "total": 15},
        session_cost=0.5,
        engine_state_updates={"cli_total_cost_usd": 1.5},
    )

    session.refresh_from_db()
    assert session.cost == pytest.approx(1.5)
    assert session.engine_state == {"harness_id": "claude", "cli_total_cost_usd": 1.5}


def detached_child(
    workspace: Any, engine_id: str
) -> tuple[HarnessSession, HarnessSession, HarnessMessage, RunOwnership]:
    """Build a settled parent with an external child missing from the task map."""
    parent, _, parent_owner = _make_attempt(workspace, harness_id=engine_id)
    assert HarnessEngineRepository.finalize_owned_turn(
        parent_owner.run_id,
        parent_owner.owner_token,
        status="interrupted",
        finish="aborted",
    )
    child, assistant, owner = _make_attempt(workspace, harness_id=engine_id)
    child.parent_id = parent.id
    child.save(update_fields=["parent_id"])
    assert HarnessRunRepository.set_identity_if_owner(
        owner.run_id, owner.owner_token, lease_id=uuid.uuid4(), lease_epoch="epoch"
    )
    return parent, child, assistant, owner


@pytest.mark.parametrize("engine_id", ["claude", "codex"])
@pytest.mark.parametrize("status", ["closing", "stale-starting", "stale-running"])
async def test_root_abort_recovers_detached_external_child(
    harness_workspace: Any, engine_id: str, status: str
) -> None:
    """Closing and expired children can be stopped once the runner confirms cleanup."""
    parent, child, assistant, owner = detached_child(harness_workspace, engine_id)
    if status == "closing":
        assert HarnessRunRepository.begin_close_if_owner(
            owner.run_id, owner.owner_token
        )
    else:
        if status == "stale-running":
            assert HarnessRunRepository.start_if_owner(owner.run_id, owner.owner_token)
        HarnessRunRepository.model.objects.filter(id=owner.run_id).update(
            heartbeat_at=timezone.now() - timedelta(minutes=10)
        )
    accessor = FakeAccessor(
        str(child.workspace_id), desktop_result={"ok": True, "lease_state": "released"}
    )
    service = HarnessService(
        run_service=HarnessRunService(), accessor_factory=lambda _: accessor
    )
    result = await service.abort_run(parent.id)
    assert result.status == "idle"
    child.refresh_from_db()
    assistant.refresh_from_db()
    attempt = HarnessRunRepository.get_by_id(owner.run_id)
    assert attempt is not None
    assert child.status == "idle"
    assert attempt.status == "interrupted"
    assert assistant.finish == "aborted"
    assert not HarnessRunRepository.is_current_owner(owner.run_id, owner.owner_token)
    assert HarnessRunRepository.get_open_for_session(child.id) is None
    releases = [
        args for action, args, _ in accessor.desktop_calls if action == "release"
    ]
    assert len(releases) == 1
    assert releases[0]["owner_id"] == str(child.id)
    assert releases[0]["lease_id"] == str(attempt.lease_id)
    assert not any(run.abort_requested for run in service.run_registry.records.values())


@pytest.mark.parametrize("engine_id", ["claude", "codex"])
@pytest.mark.parametrize("status", ["starting", "running"])
async def test_root_abort_preserves_fresh_foreign_child_ownership(
    harness_workspace: Any, engine_id: str, status: str
) -> None:
    """A healthy remote owner must not be cancelled or have its lease released."""
    parent, child, assistant, owner = detached_child(harness_workspace, engine_id)
    if status == "running":
        assert HarnessRunRepository.start_if_owner(owner.run_id, owner.owner_token)
    accessor = FakeAccessor(str(child.workspace_id))
    service = HarnessService(
        run_service=HarnessRunService(), accessor_factory=lambda _: accessor
    )
    with pytest.raises(ConflictError):
        await service.abort_run(parent.id)
    attempt = HarnessRunRepository.get_by_id(owner.run_id)
    assert attempt is not None
    assistant.refresh_from_db()
    assert attempt.status == status
    assert attempt.owner_token == owner.owner_token
    assert assistant.completed_at is None
    assert not accessor.desktop_calls
    assert not any(run.abort_requested for run in service.run_registry.records.values())


@pytest.mark.parametrize("engine_id", ["claude", "codex"])
async def test_root_abort_retries_pending_child_cleanup(
    harness_workspace: Any, engine_id: str
) -> None:
    """Unknown cleanup remains fenced and a later stop retries the same child."""
    parent, child, assistant, owner = detached_child(harness_workspace, engine_id)
    assert HarnessRunRepository.begin_close_if_owner(owner.run_id, owner.owner_token)
    accessor = FakeAccessor(
        str(child.workspace_id), desktop_result={"ok": False, "lease_state": "closing"}
    )
    service = HarnessService(
        run_service=HarnessRunService(), accessor_factory=lambda _: accessor
    )
    with pytest.raises(
        ConflictError, match="Previous engine process cleanup is pending"
    ):
        await service.abort_run(parent.id)
    child.refresh_from_db()
    assistant.refresh_from_db()
    assert child.status == "busy"
    assert assistant.completed_at is None
    pending = HarnessRunRepository.get_by_id(owner.run_id)
    assert pending is not None
    assert pending.status == "closing"
    accessor.desktop_result = {"ok": True, "lease_state": "released"}
    await service.abort_run(parent.id)
    child.refresh_from_db()
    assert child.status == "idle"
    assert HarnessRunRepository.get_open_for_session(child.id) is None


def test_run_options_keep_mutable_state_separate_between_turns() -> None:
    """A run must not inherit another run's history, skills or once grants."""
    first = RunOptions()
    second = RunOptions()

    first.history.append(LLMMessage(role="user", content="first turn"))
    first.skills.append(SkillPackage("research"))
    first.once_approved.add(("bash", "pwd"))

    assert second.history == []
    assert second.skills == []
    assert second.once_approved == set()
