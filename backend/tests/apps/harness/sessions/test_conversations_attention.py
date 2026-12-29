"""Attention flags read session IDs without materializing gate payloads."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.harness.models.interactions import QuestionRequest
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.conversations import (
    NO_ATTENTION,
    ConversationService,
    SessionAttention,
)
from apps.runners.models.workspaces import Workspace

pytestmark = pytest.mark.django_db


@pytest.fixture(params=["permission", "question"])
def gates(request: pytest.FixtureRequest) -> tuple[Any, Any, dict[str, Any]]:
    """Exercise the same projection contract for both kinds of pending gates."""
    if request.param == "permission":
        return (
            PermissionRequest,
            PermissionRequestRepository,
            {
                "tool": "exec",
                "pattern": "npm test",
            },
        )
    return (
        QuestionRequest,
        QuestionRequestRepository,
        {
            "questions": [{"question": "context " * 500}],
        },
    )


def test_pending_session_ids_are_scoped_distinct_and_payload_free(
    gates: tuple[Any, Any, dict[str, Any]],
) -> None:
    """Duplicates collapse; resolved and foreign requests cannot flag a chat."""
    model, repository, fields = gates
    organization_id, foreign_id = uuid.uuid4(), uuid.uuid4()
    session_id, other_id, resolved_id = (uuid.uuid4() for _ in range(3))
    for owner, scope, status in [
        (organization_id, session_id, "pending"),
        (organization_id, session_id, "pending"),
        (foreign_id, other_id, "pending"),
        (organization_id, resolved_id, "rejected"),
    ]:
        model.objects.create(
            organization_id=owner, session_id=scope, status=status, **fields
        )

    with CaptureQueriesContext(connection) as queries:
        ids = repository.pending_session_ids({organization_id})

    assert ids == {session_id}
    assert len(queries) == 1
    select = queries[0]["sql"].split(" FROM ")[0]
    assert select.removesuffix(' AS "session_id"') == (
        f'SELECT DISTINCT "{model._meta.db_table}"."session_id"'
    )
    assert "ORDER BY" not in queries[0]["sql"]

    # Re-read after resolution: no retained state or cache may keep the flag.
    model.objects.filter(session_id=session_id).update(status="rejected")
    assert repository.pending_session_ids({organization_id}) == set()


def test_attention_reads_only_gate_ids_and_keeps_descendant_flags(
    harness_workspace: Workspace,
) -> None:
    """Root/child lists use the projection and observe answers on the next read."""
    root = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
    )
    child = HarnessSessionRepository.create(
        workspace_id=root.workspace_id,
        organization_id=root.organization_id,
        parent_id=root.id,
    )
    beside = HarnessSessionRepository.create(
        workspace_id=root.workspace_id, organization_id=root.organization_id
    )
    question = QuestionRequest.objects.create(
        organization_id=root.organization_id,
        session_id=child.id,
        questions=[{"question": "large " * 1000}],
    )
    permission = PermissionRequest.objects.create(
        organization_id=root.organization_id,
        session_id=child.id,
        tool="exec",
        pattern="npm test",
    )
    service = ConversationService()
    with CaptureQueriesContext(connection) as queries:
        flags = service.attention_for_sessions([root, child, beside])
    waiting = SessionAttention(needs_attention=True, attention_kind="both")
    assert flags == {root.id: waiting, child.id: waiting, beside.id: NO_ATTENTION}
    for query in queries.captured_queries:
        assert "questions" not in query["sql"]
        assert "pattern" not in query["sql"]

    QuestionRequest.objects.filter(pk=question.pk).update(status="answered")
    assert service.attention_for_sessions([root])[root.id] == SessionAttention(
        needs_attention=True, attention_kind="permission"
    )
    PermissionRequestRepository.mark_resolved(
        permission, approved=False, remember="once"
    )
    with CaptureQueriesContext(connection) as queries:
        assert service.attention_for_sessions([root])[root.id] == NO_ATTENTION
    # Nothing is pending: two ID projections, no ancestry read.
    assert len(queries) == 2
