"""Tests for persisting the interruption of turns after a backend restart."""

from __future__ import annotations

import uuid

import pytest
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.run_recovery import RunRecoveryRepository as Repo

pytestmark = pytest.mark.django_db

ERROR = "Backend restarted"


def _session(harness_session, *, parent=None, engine="native", status="busy"):
    return HarnessSession.objects.create(
        workspace_id=harness_session.workspace_id,
        organization_id=harness_session.organization_id,
        parent=parent,
        harness_id=engine,
        status=status,
    )


def _answer(session, *, done: bool = False) -> HarnessMessage:
    message = HarnessMessageRepository.create(session_id=session.id, role="assistant")
    if done:
        HarnessMessage.objects.filter(pk=message.pk).update(completed_at=timezone.now())
    return message


def _owned(session, answer) -> HarnessRun:
    return HarnessRun.objects.create(
        session=session,
        assistant_message=answer,
        organization_id=session.organization_id,
        status=HarnessRunStatus.RUNNING,
    )


def test_a_restart_settles_every_unowned_turn(harness_session) -> None:
    harness_session.status = "busy"
    harness_session.save()
    open_answer = _answer(harness_session)
    done = _answer(harness_session, done=True)
    part = HarnessPart.objects.create(message=open_answer, type="tool", state="running")
    finished_part = HarnessPart.objects.create(
        message=open_answer, type="text", state="completed", position=1
    )
    stopped = _session(harness_session, status="error")
    earlier = timezone.now()
    settled_turn = ProviderTurn.objects.create(
        assistant_message=done,
        organization_id=harness_session.organization_id,
        active=False,
        completed_at=earlier,
    )
    gate = QuestionRequest.objects.create(
        organization_id=harness_session.organization_id, session_id=harness_session.id
    )
    turn = ProviderTurn.objects.create(
        assistant_message=open_answer,
        organization_id=harness_session.organization_id,
        holder_tokens=["h"],
    )
    at = timezone.now()
    assert Repo.recover_backend_restart(at=at, error=ERROR) == 1
    open_answer.refresh_from_db()
    assert (open_answer.finish, open_answer.error, open_answer.completed_at) == (
        "aborted",
        ERROR,
        at,
    )
    done.refresh_from_db()
    assert done.finish == ""
    part.refresh_from_db()
    assert part.state == "error"
    gate.refresh_from_db()
    assert gate.status == "rejected"
    harness_session.refresh_from_db()
    assert harness_session.status == "idle"
    turn.refresh_from_db()
    assert (turn.active, turn.holder_tokens) == (False, [])
    finished_part.refresh_from_db()
    assert finished_part.state == "completed"
    stopped.refresh_from_db()
    assert stopped.status == "error"
    settled_turn.refresh_from_db()
    assert settled_turn.completed_at == earlier


def test_owned_runs_and_external_children_keep_their_turns(harness_session) -> None:
    root = _session(harness_session)
    root_answer = _answer(root)
    _owned(root, root_answer)
    external_child = _session(harness_session, parent=root, engine="claude")
    native_child = _session(harness_session, parent=root)
    external_answer = _answer(external_child)
    native_answer = _answer(native_child)
    assert Repo.recover_backend_restart(at=timezone.now(), error=ERROR) == 1
    for kept in (root_answer, external_answer):
        kept.refresh_from_db()
        assert kept.completed_at is None
    native_answer.refresh_from_db()
    assert native_answer.finish == "aborted"


def test_old_child_projections_are_settled_after_the_ancestor(harness_session) -> None:
    root = _session(harness_session)
    child = _session(harness_session, parent=root, engine="claude")
    grandchild = _session(harness_session, parent=child, engine="codex")
    owned_child = _session(harness_session, parent=root, engine="claude")
    native = _session(harness_session, parent=root)
    answers = {s.id: _answer(s) for s in (child, grandchild, owned_child, native)}
    _owned(owned_child, answers[owned_child.id])
    Repo.interrupt_unowned_descendants(root.id, at=timezone.now(), error=ERROR)
    settled = {
        session_id
        for session_id, answer in answers.items()
        if HarnessMessage.objects.get(pk=answer.pk).completed_at is not None
    }
    assert settled == {child.id, grandchild.id}


def test_the_first_assistant_and_its_interruption(harness_session) -> None:
    assert Repo.first_assistant(harness_session.id) is None
    first = _answer(harness_session)
    second = _answer(harness_session)
    assert Repo.first_assistant(harness_session.id) == first
    at = timezone.now()
    Repo.interrupt_message(second.id, at=at, error=ERROR)
    second.refresh_from_db()
    assert (second.finish, second.completed_at) == ("aborted", at)
    assert Repo.has_other_incomplete_assistant(harness_session.id, first.id) is False
    assert Repo.has_other_incomplete_assistant(harness_session.id, second.id) is True
    assert Repo.has_other_incomplete_assistant(harness_session.id, None) is True


def test_linked_descendants_follow_subtask_parts(harness_session) -> None:
    answer = _answer(harness_session)
    child = _session(harness_session, parent=harness_session)
    grandchild = _session(harness_session, parent=child)
    unlinked = _session(harness_session, parent=harness_session)
    for position, meta in enumerate(
        (
            {"child_session_id": str(child.id)},
            {"child_session_id": ""},
            {"child_session_id": str(uuid.uuid4())},
            {},
        )
    ):
        HarnessPart.objects.create(
            message=answer, type="subtask", meta=meta, position=position
        )
    linked = Repo.linked_descendant_ids(answer.id)
    assert linked == {child.id, grandchild.id}
    assert unlinked.id not in linked
    child_answer = _answer(child)
    Repo.interrupt_descendants(linked, at=timezone.now(), error=ERROR)
    child_answer.refresh_from_db()
    assert child_answer.finish == "aborted"
    child.refresh_from_db()
    assert child.status == "idle"


def test_only_busy_roots_are_idled(harness_session) -> None:
    stopped = _session(harness_session, status="error")
    busy = _session(harness_session)
    Repo.idle_busy_session(stopped.id)
    Repo.idle_busy_session(busy.id)
    stopped.refresh_from_db()
    busy.refresh_from_db()
    assert (stopped.status, busy.status) == ("error", "idle")


def test_pending_gates_are_rejected_per_turn(harness_session) -> None:
    org = harness_session.organization_id
    mine, other = uuid.uuid4(), uuid.uuid4()
    gates = [
        PermissionRequest.objects.create(
            organization_id=org,
            session_id=harness_session.id,
            message_id=message,
            tool="bash",
            pattern="ls",
        )
        for message in (mine, other)
    ]
    at = timezone.now()
    Repo.reject_pending_inputs({harness_session.id}, at=at, message_id=mine)
    statuses = [PermissionRequest.objects.get(pk=g.pk).status for g in gates]
    assert statuses == ["rejected", "pending"]
    Repo.reject_pending_inputs({harness_session.id}, at=at)
    assert PermissionRequest.objects.get(pk=gates[1].pk).status == "rejected"
