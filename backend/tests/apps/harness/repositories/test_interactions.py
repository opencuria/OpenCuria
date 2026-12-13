"""Tests for persisting agent questions that await a user answer."""

from __future__ import annotations

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.harness.models.interactions import QuestionRequestStatus
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.sessions import HarnessSessionRepository

pytestmark = pytest.mark.django_db

QUESTIONS: list[dict[str, object]] = [{"question": "Which branch?", "options": []}]


def _ask(session, **extra):
    return QuestionRequestRepository.create(
        organization_id=session.organization_id,
        session_id=session.id,
        questions=QUESTIONS,
        **extra,
    )


def test_a_new_question_is_pending_with_defaults(harness_session) -> None:
    request = _ask(harness_session)
    assert request.status == QuestionRequestStatus.PENDING
    assert (request.call_id, request.workspace_id, request.message_id) == (
        "",
        None,
        None,
    )
    assert request.questions == QUESTIONS
    assert request.questions is not QUESTIONS
    assert QuestionRequestRepository.get_by_id(request.id) == request
    stored = _ask(
        harness_session, call_id="call-1", workspace_id=harness_session.workspace_id
    )
    assert (stored.call_id, stored.workspace_id) == (
        "call-1",
        harness_session.workspace_id,
    )


def test_pending_lists_exclude_resolved_questions(harness_session) -> None:
    first, second, done = (_ask(harness_session) for _ in range(3))
    QuestionRequestRepository.resolve(
        done, answers=["main"], status=QuestionRequestStatus.ANSWERED
    )
    assert QuestionRequestRepository.list_pending_for_session(harness_session.id) == [
        first,
        second,
    ]
    assert QuestionRequestRepository.list_pending_for_sessions(
        [harness_session.id]
    ) == [first, second]


def test_pending_session_ids_name_sessions_once(harness_session) -> None:
    other = HarnessSessionRepository.create(
        workspace_id=harness_session.workspace_id,
        organization_id=harness_session.organization_id,
        title="Other",
    )
    idle = HarnessSessionRepository.create(
        workspace_id=harness_session.workspace_id,
        organization_id=harness_session.organization_id,
        title="Idle",
    )
    _ask(harness_session)
    _ask(harness_session)
    rejected = _ask(other)
    QuestionRequestRepository.resolve(
        rejected, answers=[], status=QuestionRequestStatus.REJECTED
    )
    ids = [harness_session.id, other.id, idle.id]
    assert QuestionRequestRepository.pending_session_ids(ids) == {harness_session.id}


def test_empty_session_lists_need_no_query() -> None:
    with CaptureQueriesContext(connection) as queries:
        assert QuestionRequestRepository.list_pending_for_sessions([]) == []
        assert QuestionRequestRepository.pending_session_ids([]) == set()
    assert len(queries) == 0


def test_resolving_stores_answers_and_time(harness_session) -> None:
    request = _ask(harness_session)
    answers: list[object] = [["main"]]
    resolved = QuestionRequestRepository.resolve(
        request, answers=answers, status=QuestionRequestStatus.ANSWERED
    )
    resolved.refresh_from_db()
    assert resolved.answers == [["main"]]
    assert resolved.status == QuestionRequestStatus.ANSWERED
    assert resolved.resolved_at is not None
