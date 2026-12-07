"""Tests for durable external-engine run attempts and owner-token fencing."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.repositories.engine_runs import (
    INTERRUPTED_ERROR,
)
from apps.harness.repositories.engine_runs import (
    HarnessRunRepository as Repo,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from common.exceptions import ConflictError

pytestmark = pytest.mark.django_db


@pytest.fixture
def claude_session(harness_workspace) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=harness_workspace,
        organization_id=harness_workspace.runner.organization_id,
        harness_id="claude",
        status="busy",
    )


def _answer(session: HarnessSession, engine: str = "claude") -> HarnessMessage:
    return HarnessMessageRepository.create(
        session_id=session.id, role="assistant", harness_id=engine
    )


def _attempt(session: HarnessSession) -> HarnessRun:
    return Repo.create_attempt(
        session_id=session.id, assistant_message_id=_answer(session).id
    )


def test_an_attempt_matches_its_session_engine_and_turn(claude_session) -> None:
    run = _attempt(claude_session)
    assert (run.status, run.harness_id) == (HarnessRunStatus.STARTING, "claude")
    assert run.organization_id == claude_session.organization_id
    assert Repo.get_by_id(run.id) == run
    assert Repo.get_open_for_session(claude_session.id) == run
    assert Repo.list_open_for_sessions([claude_session.id]) == [run]
    assert Repo.list_open_for_sessions([]) == []
    assert Repo.list_open() == [run]


def test_attempts_are_refused_for_wrong_inputs(claude_session, harness_session) -> None:
    with pytest.raises(HarnessSession.DoesNotExist):
        Repo.create_attempt(session_id=uuid.uuid4(), assistant_message_id=uuid.uuid4())
    for engine in ("", "native", "codex"):
        with pytest.raises(ValueError, match="non-native session engine"):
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
                session_id=claude_session.id, assistant_message_id=message.id
            )
    native_answer = HarnessMessageRepository.create(
        session_id=harness_session.id, role="assistant"
    )
    with pytest.raises(ValueError, match="non-native session engine"):
        Repo.create_attempt(
            session_id=harness_session.id,
            assistant_message_id=native_answer.id,
            harness_id="native",
        )
    assert not HarnessRun.objects.exists()


def test_one_unresolved_attempt_per_session(claude_session) -> None:
    run = _attempt(claude_session)
    with pytest.raises(ConflictError, match="unresolved run"):
        _attempt(claude_session)
    HarnessRun.objects.filter(pk=run.pk).update(status=HarnessRunStatus.COMPLETED)
    assert _attempt(claude_session).id != run.id


def test_only_the_owner_starts_touches_and_closes(claude_session) -> None:
    run = _attempt(claude_session)
    stranger = uuid.uuid4()
    assert not Repo.start_if_owner(run.id, stranger)
    assert Repo.start_if_owner(run.id, run.owner_token)
    assert not Repo.start_if_owner(run.id, run.owner_token)
    assert Repo.is_current_owner(run.id, run.owner_token)
    assert not Repo.is_current_owner(run.id, stranger)
    earlier = timezone.now() - timedelta(minutes=5)
    assert Repo.touch_if_owner(run.id, run.owner_token, now=earlier)
    assert not Repo.touch_if_owner(run.id, stranger)
    assert not Repo.ensure_closing(run.id)
    assert Repo.begin_close_if_owner(run.id, run.owner_token)
    assert Repo.ensure_closing(run.id)
    assert not Repo.is_current_owner(run.id, run.owner_token)
    assert Repo.is_owner_for_finalization(run.id, run.owner_token)
    assert not Repo.touch_if_owner(run.id, run.owner_token)
    assert not Repo.begin_close_if_owner(run.id, run.owner_token)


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


def test_a_stale_owner_is_fenced_with_a_new_token(claude_session) -> None:
    run = _attempt(claude_session)
    now = timezone.now()
    HarnessRun.objects.filter(pk=run.pk).update(heartbeat_at=now - timedelta(minutes=2))
    assert not Repo.begin_close_if_stale(run.id, cutoff=now - timedelta(minutes=5))
    assert not Repo.begin_close_if_stale(run.id, cutoff=now, owner_token=uuid.uuid4())
    assert Repo.begin_close_if_stale(run.id, cutoff=now, owner_token=run.owner_token)
    stored = Repo.get_by_id(run.id)
    assert stored is not None
    assert stored.status == HarnessRunStatus.CLOSING
    assert stored.owner_token != run.owner_token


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
