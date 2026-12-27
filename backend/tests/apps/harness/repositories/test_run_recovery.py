"""Tests for settling the turns that no run belongs to any more."""

from __future__ import annotations

import uuid

import pytest
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.commands import HarnessCommandRepository as Commands
from apps.harness.repositories.engine_transcripts import HarnessEngineRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.run_recovery import RunRecoveryRepository as Repo
from tests.apps.harness.execution.commands_fixtures import claim, present
from tests.support.row_locks import race_behind_lock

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


def test_every_turn_without_a_run_is_settled(harness_session) -> None:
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
    assert Repo.settle_unowned(at=at, error=ERROR) == 1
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
    assert Repo.settle_unowned(at=timezone.now(), error=ERROR) == 1
    for kept in (root_answer, external_answer):
        kept.refresh_from_db()
        assert kept.completed_at is None
    native_answer.refresh_from_db()
    assert native_answer.finish == "aborted"


@pytest.mark.django_db(transaction=True)
def test_a_turn_that_ends_while_the_sweep_waits_keeps_its_followers(
    harness_session,
) -> None:
    """The recap of an answer that just ended still needs its accounts."""
    session = _session(harness_session, engine="codex")
    answer = _answer(session)
    run = _owned(session, answer)
    turn = ProviderTurn.objects.create(
        assistant_message=answer,
        organization_id=session.organization_id,
        holder_tokens=["summary"],
    )

    def end() -> None:
        assert HarnessEngineRepository.finalize_owned_turn(
            run.id, run.owner_token, status="completed", finish="stop"
        )

    def sweep() -> int:
        return Repo.settle_unowned(at=timezone.now(), error=ERROR)

    assert race_behind_lock(end, [sweep]) == [0]
    turn.refresh_from_db()
    assert (turn.active, turn.holder_tokens) == (True, ["summary"])
    answer.refresh_from_db()
    assert (answer.finish, answer.error) == ("stop", "")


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


def test_a_missing_answer_link_is_found_from_the_session(harness_session) -> None:
    assert Repo.first_assistant(harness_session.id) is None
    first = _answer(harness_session)
    _answer(harness_session)
    assert Repo.first_assistant(harness_session.id) == first


def test_a_busy_session_is_idled_only_without_a_run_in_its_tree(
    harness_session,
) -> None:
    root = _session(harness_session)
    external_child = _session(harness_session, parent=root, engine="claude")
    native_child = _session(harness_session, parent=root)
    run = _owned(root, _answer(root))
    assert not Repo.release_stale_busy(root.id)
    # The engine of the root drives it; a native subagent has a run of its own.
    assert not Repo.release_stale_busy(external_child.id)
    assert Repo.release_stale_busy(native_child.id)
    HarnessRun.objects.filter(id=run.id).update(status="completed")
    assert Repo.release_stale_busy(root.id)
    assert Repo.release_stale_busy(external_child.id)
    assert Repo.release_stale_busy(uuid.uuid4())
    for row in (root, external_child, native_child):
        row.refresh_from_db()
        assert row.status == "idle"
    stopped = _session(harness_session, status="error")
    assert Repo.release_stale_busy(stopped.id)
    stopped.refresh_from_db()
    assert stopped.status == "error"


def test_a_start_is_awaited_until_it_was_answered(harness_session) -> None:
    session_id = harness_session.id
    assert not Repo.awaits_admission(session_id)
    start = Commands.enqueue("start", {"session_id": str(session_id)})
    assert Repo.awaits_admission(session_id)
    Commands.enqueue("abort", {"session_id": str(session_id)})
    owner = present()
    assert claim(owner, allowed_kinds={"abort"})
    # The stop ended it before anybody carried it out.
    assert not Repo.awaits_admission(session_id)
    assert Commands.get(start.id).state == "completed"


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
