"""Tests for persisting agent questions that await a user answer."""

from __future__ import annotations

import uuid

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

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
    _ask(harness_session)
    _ask(harness_session)
    rejected = _ask(other)
    QuestionRequestRepository.resolve(
        rejected, answers=[], status=QuestionRequestStatus.REJECTED
    )
    organization_ids = {harness_session.organization_id}
    assert QuestionRequestRepository.pending_session_ids(organization_ids) == {
        harness_session.id
    }
    assert QuestionRequestRepository.pending_session_ids({uuid.uuid4()}) == set()


def test_empty_session_lists_need_no_query() -> None:
    with CaptureQueriesContext(connection) as queries:
        assert QuestionRequestRepository.list_pending_for_sessions([]) == []
        assert QuestionRequestRepository.pending_session_ids([]) == set()
    assert len(queries) == 0


def test_resolving_stores_answers_and_time(harness_session) -> None:
    request = _ask(harness_session)
    answers: list[object] = [["main"]]
    assert QuestionRequestRepository.resolve(
        request, answers=answers, status=QuestionRequestStatus.ANSWERED
    )
    request.refresh_from_db()
    assert request.answers == [["main"]]
    assert request.status == QuestionRequestStatus.ANSWERED
    assert request.resolved_at is not None


def test_the_first_answer_counts_and_is_used_once(harness_session) -> None:
    request = _ask(harness_session)
    assert not QuestionRequestRepository.consume(request.id, timezone.now())
    assert QuestionRequestRepository.resolve(request, answers=["a"], status="answered")
    assert not QuestionRequestRepository.resolve(request, answers=[], status="rejected")
    request.refresh_from_db()
    assert (request.status, request.answers) == ("answered", ["a"])
    assert QuestionRequestRepository.consume(request.id, timezone.now())
    assert not QuestionRequestRepository.consume(request.id, timezone.now())


def test_a_repeated_call_finds_its_unused_request(harness_session) -> None:
    """By its ID; an engine that repeats it under a new one by its questions."""
    message_id = uuid.uuid4()
    rows = [
        QuestionRequestRepository.create(
            organization_id=harness_session.organization_id,
            session_id=harness_session.id,
            message_id=message_id,
            call_id=call_id,
            questions=[{"question": question}],
        )
        for call_id, question in (("a", "Go?"), ("b", "Go?"), ("", "Stay?"))
    ]

    def find(call_id: str, question: str) -> uuid.UUID | None:
        found = QuestionRequestRepository.find_asked(
            session_id=harness_session.id,
            message_id=message_id,
            call_id=call_id,
            questions=[{"question": question}],
        )
        return found.id if found else None

    assert find("b", "Go?") == rows[1].id
    assert find("new", "Go?") == rows[0].id
    assert find("", "Go?") == rows[0].id
    assert find("new", "Else?") is None
    QuestionRequestRepository.resolve(rows[0], answers=["x"], status="answered")
    assert find("a", "Go?") == rows[0].id
    QuestionRequestRepository.consume(rows[0].id, timezone.now())
    assert find("a", "Go?") == rows[1].id
