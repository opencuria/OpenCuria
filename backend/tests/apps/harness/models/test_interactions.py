"""Question requests: pending until answered, labelled without their questions."""

from __future__ import annotations

import uuid

import pytest

from apps.harness.models.interactions import QuestionRequest, QuestionRequestStatus

pytestmark = pytest.mark.django_db


def test_a_new_question_waits_and_its_label_hides_the_questions():
    session_id = uuid.uuid4()
    request = QuestionRequest.objects.create(
        organization_id=uuid.uuid4(),
        session_id=session_id,
        questions=[{"question": "Deploy to prod with token abc?"}],
    )
    assert (request.status, request.answers, request.resolved_at) == (
        QuestionRequestStatus.PENDING,
        [],
        None,
    )
    assert str(request) == f"QuestionRequest(pending, session={str(session_id)[:8]})"
    assert "token" not in str(request)


def test_the_newest_questions_come_first():
    org = uuid.uuid4()
    older = QuestionRequest.objects.create(organization_id=org, session_id=uuid.uuid4())
    newer = QuestionRequest.objects.create(organization_id=org, session_id=uuid.uuid4())
    assert list(QuestionRequest.objects.filter(organization_id=org)) == [newer, older]
