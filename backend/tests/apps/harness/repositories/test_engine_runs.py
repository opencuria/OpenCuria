"""Tests for the durable runs of all engines, their owners and fencing."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.engine_runs import (
    INTERRUPTED_ERROR,
    UNFINISHED_ERROR,
)
from apps.harness.repositories.engine_runs import (
    HarnessRunRepository as Repo,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from common.exceptions import ConflictError
from tests.apps.harness.execution.commands_fixtures import move, present, running
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db


@pytest.fixture
def claude_session(harness_workspace) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=harness_workspace,
        organization_id=harness_workspace.organization_id,
        harness_id="claude",
        status="busy",
    )


def _answer(session: HarnessSession, engine: str = "claude") -> HarnessMessage:
    return HarnessMessageRepository.create(
        session_id=session.id, role="assistant", harness_id=engine
    )


def _attempt(session: HarnessSession, worker_id: uuid.UUID | None = None) -> HarnessRun:
    return Repo.create_attempt(
        session_id=session.id,
        assistant_message_id=_answer(session, session.harness_id).id,
        harness_id=session.harness_id,
        worker_id=worker_id,
    )


def test_an_attempt_matches_its_session_engine_and_turn(claude_session) -> None:
    run = _attempt(claude_session)
    assert (run.status, run.harness_id) == (HarnessRunStatus.STARTING, "claude")
    assert run.organization_id == claude_session.organization_id
    assert Repo.get_by_id(run.id) == run
    assert Repo.get_open_for_session(claude_session.id) == run
    assert Repo.list_open_for_sessions([claude_session.id]) == [run]
    assert Repo.list_open_for_sessions([]) == []


def test_attempts_are_refused_for_wrong_inputs(claude_session, harness_session) -> None:
    with pytest.raises(HarnessSession.DoesNotExist):
        Repo.create_attempt(session_id=uuid.uuid4(), assistant_message_id=uuid.uuid4())
    for engine in ("", "native", "codex"):
        with pytest.raises(ValueError, match="must match the session's engine"):
            Repo.create_attempt(
                session_id=claude_session.id,
                assistant_message_id=_answer(claude_session).id,
                harness_id=engine,
            )
    foreign = _answer(harness_session, engine="claude")
    native = _answer(claude_session, engine="native")
    for message in (foreign, native):
        with pytest.raises(ValueError, match="belong to the session and engine"):
            Repo.create_attempt(
                session_id=claude_session.id,
                assistant_message_id=message.id,
                harness_id="claude",
            )
    assert not HarnessRun.objects.exists()


def test_a_native_run_is_owned_like_every_other(harness_session) -> None:
    owner = present()
    run = _attempt(harness_session, owner)
    assert (run.harness_id, run.worker_id) == ("native", owner)


def test_a_worker_declared_dead_admits_nothing_when_it_wakes(harness_session) -> None:
    """The requester was told that its start was interrupted."""
    with pytest.raises(ConflictError) as raised:
        _attempt(harness_session, uuid.uuid4())
    assert raised.value.code == "execution_lost"
    assert not HarnessRun.objects.exists()


def test_one_unresolved_attempt_per_session(claude_session) -> None:
    run = _attempt(claude_session)
    with pytest.raises(ConflictError, match="unresolved run"):
        _attempt(claude_session)
    HarnessRun.objects.filter(pk=run.pk).update(status=HarnessRunStatus.COMPLETED)
    assert _attempt(claude_session).id != run.id


def test_a_turn_that_had_its_run_gets_no_second_one(claude_session) -> None:
    run = _attempt(claude_session)
    HarnessRun.objects.filter(pk=run.pk).update(status=HarnessRunStatus.COMPLETED)
    with pytest.raises(ConflictError, match="unresolved run"):
        Repo.create_attempt(
            session_id=claude_session.id,
            assistant_message_id=run.assistant_message_id,
            harness_id="claude",
        )
    assert HarnessRun.objects.get() == run


def test_only_the_owner_starts_and_closes(claude_session) -> None:
    run = _attempt(claude_session)
    stranger = uuid.uuid4()
    assert not Repo.start_if_owner(run.id, stranger)
    assert Repo.start_if_owner(run.id, run.owner_token)
    # The answer may get lost in an outage: the owner asks again.
    assert Repo.start_if_owner(run.id, run.owner_token)
    assert Repo.is_current_owner(run.id, run.owner_token)
    assert not Repo.is_current_owner(run.id, stranger)
    assert Repo.owns(run.id, run.owner_token)
    assert not Repo.owns(run.id, stranger)
    assert not Repo.begin_close_if_owner(run.id, stranger)
    assert Repo.begin_close_if_owner(run.id, run.owner_token)
    assert Repo.begin_close_if_owner(run.id, run.owner_token)
    assert not Repo.start_if_owner(run.id, run.owner_token)
    assert not Repo.is_current_owner(run.id, run.owner_token)
    assert Repo.is_owner_for_finalization(run.id, run.owner_token)
    assert Repo.owns(run.id, run.owner_token)


def test_all_runs_of_a_worker_are_renewed_with_one_statement(
    harness_workspace,
) -> None:
    owner, other = present(), present(state="draining")
    rows = [running(create_session(harness_workspace), owner) for _ in range(3)]
    past = timezone.now() - timedelta(minutes=3)
    HarnessRun.objects.update(heartbeat_at=past)
    owned = {row.id: row.owner_token for row in rows}
    with CaptureQueriesContext(connection) as queries:
        assert Repo.touch_all(owner, owned) == set()
    assert len(queries) == 1
    assert not HarnessRun.objects.filter(heartbeat_at=past).exists()

    # One was taken over, one is being closed by this worker, one goes on.
    HarnessRun.objects.update(heartbeat_at=past)
    move(rows[0], other)
    Repo.begin_close_if_owner(rows[1].id, rows[1].owner_token)
    assert Repo.touch_all(owner, owned) == {rows[0].id}
    assert set(
        HarnessRun.objects.filter(heartbeat_at=past).values_list("id", flat=True)
    ) == {rows[0].id, rows[1].id}


def test_a_deleted_run_is_lost(harness_session) -> None:
    owner = present()
    run = running(harness_session, owner)
    HarnessRun.objects.all().delete()
    assert Repo.touch_all(owner, {run.id: run.owner_token}) == {run.id}


def test_the_lease_identity_is_set_once(claude_session) -> None:
    run = _attempt(claude_session)
    lease = uuid.uuid4()
    with pytest.raises(ValueError, match="lease_id must be a UUID"):
        Repo.set_identity_if_owner(
            run.id, run.owner_token, lease_id="x", lease_epoch="1"
        )
    for epoch in ("", "  ", "e" * 129):
        with pytest.raises(ValueError, match="lease_epoch"):
            Repo.set_identity_if_owner(
                run.id, run.owner_token, lease_id=lease, lease_epoch=epoch
            )
    assert Repo.set_identity_if_owner(
        run.id, run.owner_token, lease_id=str(lease), lease_epoch=" epoch-1 "
    )
    assert Repo.set_identity_if_owner(
        run.id, run.owner_token, lease_id=lease, lease_epoch="epoch-1"
    )
    assert not Repo.set_identity_if_owner(
        run.id, run.owner_token, lease_id=lease, lease_epoch="epoch-2"
    )
    assert not Repo.set_identity_if_owner(
        run.id, run.owner_token, lease_id=uuid.uuid4(), lease_epoch="epoch-1"
    )
    stored = Repo.get_by_id(run.id)
    assert stored is not None
    assert (stored.lease_id, stored.lease_epoch) == (lease, "epoch-1")


def test_taking_a_run_for_recovery_fences_its_owner(claude_session) -> None:
    run = _attempt(claude_session, present())
    taken = Repo.take_for_recovery(run)
    assert taken is not None
    assert (taken.status, taken.worker_id) == (HarnessRunStatus.CLOSING, None)
    assert taken.owner_token != run.owner_token
    assert not Repo.owns(run.id, run.owner_token)
    # Whoever read the run before that is too late.
    assert Repo.take_for_recovery(run) is None
    # A recovery that could not finish is taken over like the run itself.
    again = Repo.take_for_recovery(taken)
    assert again is not None
    assert again.owner_token != taken.owner_token


def test_a_run_whose_owner_shows_a_sign_of_life_is_not_taken(claude_session) -> None:
    owner = present()
    run = running(claude_session, owner)
    read = HarnessRun.objects.get(id=run.id)
    Repo.touch_all(owner, {run.id: run.owner_token})
    assert Repo.take_for_recovery(read) is None
    assert Repo.owns(run.id, run.owner_token)


def test_who_has_no_owner_and_who_was_forgotten(harness_workspace) -> None:
    living, gone = present(state="draining"), uuid.uuid4()
    now = timezone.now()

    def run(worker_id: uuid.UUID | None, **fields: object) -> HarnessRun:
        return running(create_session(harness_workspace), worker_id, **fields)

    owned = run(living)
    ownerless = run(gone)
    unfinished = run(None, status="closing")
    # LEGACY(worker-without-ownership): a worker of the previous release drives it.
    earlier_release = run(None)
    handed_over = run(gone, handover_status="ready")
    run(gone, status="completed", completed_at=now)
    overdue = run(living, heartbeat_at=now - timedelta(minutes=5))
    cutoff = now - timedelta(minutes=4)

    assert Repo.list_ownerless() == [ownerless, unfinished]
    assert Repo.list_overdue(cutoff) == [overdue]

    def abandoned(row: HarnessRun, by: uuid.UUID | None = None) -> bool:
        return Repo.is_abandoned(row, by=by, overdue=cutoff)

    assert [abandoned(row) for row in (ownerless, unfinished, overdue)] == [True] * 3
    assert [abandoned(row) for row in (owned, earlier_release, handed_over)] == [
        False
    ] * 3
    # A worker asks only about sessions it does not drive itself.
    assert abandoned(owned, by=living)
    assert Repo.count_by_worker() == {living: 2, gone: 2, None: 2}


def test_an_interrupted_attempt_settles_its_turn(claude_session) -> None:
    run = _attempt(claude_session)
    message = run.assistant_message
    running = HarnessPart.objects.create(message=message, type="tool", state="running")
    turn = ProviderTurn.objects.create(
        assistant_message=message,
        organization_id=claude_session.organization_id,
        holder_tokens=["h"],
    )
    Repo.begin_close_if_owner(run.id, run.owner_token)
    assert not Repo.finish_interrupted_after_cleanup(run.id, owner_token=uuid.uuid4())
    at = timezone.now()
    assert Repo.finish_interrupted_after_cleanup(
        run.id, owner_token=run.owner_token, now=at
    )
    assert not Repo.finish_interrupted_after_cleanup(
        run.id, owner_token=run.owner_token
    )
    stored = Repo.get_by_id(run.id)
    assert stored is not None
    assert (stored.status, stored.error, stored.completed_at) == (
        HarnessRunStatus.INTERRUPTED,
        INTERRUPTED_ERROR,
        at,
    )
    message.refresh_from_db()
    assert (message.finish, message.error) == ("aborted", INTERRUPTED_ERROR)
    running.refresh_from_db()
    assert running.state == "error"
    turn.refresh_from_db()
    assert turn.active is False
    claude_session.refresh_from_db()
    assert (claude_session.status, claude_session.last_message_at) == ("idle", at)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"finish": "stop"}, "completed"),
        ({"finish": "aborted"}, "interrupted"),
        ({"finish": "error", "error": "no credit"}, "error"),
    ],
)
def test_a_run_ends_as_its_stored_answer_says(harness_session, answer, expected):
    run = running(harness_session, present())
    HarnessMessage.objects.filter(id=run.assistant_message_id).update(
        completed_at=timezone.now(), **answer
    )
    assert not Repo.finish_if_owner(run.id, uuid.uuid4())
    assert Repo.finish_if_owner(run.id, run.owner_token)
    run.refresh_from_db()
    harness_session.refresh_from_db()
    assert (run.status, harness_session.status) == (expected, "idle")
    # The session runs its next turn already when the end is repeated.
    HarnessSession.objects.update(status="busy")
    assert Repo.finish_if_owner(run.id, run.owner_token)
    harness_session.refresh_from_db()
    assert harness_session.status == "busy"


def test_a_run_without_a_stored_answer_ends_as_an_error(harness_session) -> None:
    run = running(harness_session, present())
    part = HarnessPart.objects.create(
        message=run.assistant_message, type="tool", state="running"
    )
    assert Repo.finish_if_owner(run.id, run.owner_token)
    for row in (run, part, harness_session):
        row.refresh_from_db()
    message = HarnessMessage.objects.get(id=run.assistant_message_id)
    assert (run.status, part.state, harness_session.status) == (
        "error",
        "error",
        "idle",
    )
    assert (message.finish, message.error) == ("error", UNFINISHED_ERROR)
    assert message.completed_at is not None


def test_an_answer_stored_before_its_worker_died_is_kept(harness_session) -> None:
    """A native answer is complete before its run ends."""
    run = running(harness_session, uuid.uuid4())
    HarnessMessage.objects.filter(id=run.assistant_message_id).update(
        finish="stop", content="done", completed_at=timezone.now()
    )
    taken = Repo.take_for_recovery(HarnessRun.objects.get(id=run.id))
    assert taken is not None
    assert Repo.finish_interrupted_after_cleanup(
        taken.id, owner_token=taken.owner_token
    )
    run.refresh_from_db()
    message = HarnessMessage.objects.get(id=run.assistant_message_id)
    assert (run.status, run.error) == ("completed", "")
    assert (message.finish, message.content) == ("stop", "done")
    harness_session.refresh_from_db()
    assert harness_session.status == "idle"
