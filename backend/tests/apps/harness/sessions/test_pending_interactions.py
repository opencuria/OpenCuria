"""Scope, freshness and bounded query work for combined pending gate reads."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.harness.interactions.service import InteractionService
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from common.exceptions import NotFoundError

pytestmark = pytest.mark.django_db


@pytest.fixture
def interactions() -> InteractionService:
    """Read persisted gates without execution or transport dependencies."""

    async def emit(_event: str, _data: dict[str, Any], _workspace: str) -> None:
        pass

    return InteractionService(emit=emit, is_running=lambda _session: False)


def _gates(session: HarnessSession) -> tuple[PermissionRequest, QuestionRequest]:
    permission = PermissionRequestRepository.create(
        organization_id=session.organization_id,
        workspace_id=session.workspace_id,
        session_id=session.id,
        call_id="call-1",
        tool="bash",
        pattern="pwd",
    )
    question = QuestionRequestRepository.create(
        organization_id=session.organization_id,
        workspace_id=session.workspace_id,
        session_id=session.id,
        call_id="call-1",
        questions=[{"question": "Go?"}],
    )
    return permission, question


def _session_in(
    root: HarnessSession,
    *,
    parent_id: uuid.UUID | None = None,
    agent_name: str = "build",
) -> HarnessSession:
    return HarnessSessionRepository.create(
        workspace_id=root.workspace_id,
        organization_id=root.organization_id,
        parent_id=parent_id,
        agent_name=agent_name,
    )


@pytest.mark.parametrize("include_descendants", [False, True])
def test_pending_read_preserves_scope_order_and_payloads(
    harness_session: HarnessSession,
    interactions: InteractionService,
    include_descendants: bool,
) -> None:
    """Root/child gates retain attribution; resolved and sibling gates stay out."""
    root = harness_session
    child = _session_in(root, parent_id=root.id, agent_name="explore")
    root_permission, root_question = _gates(root)
    child_permission, child_question = _gates(child)
    _gates(_session_in(root))
    resolved_permission, resolved_question = _gates(child)
    PermissionRequestRepository.mark_resolved(
        resolved_permission, approved=True, remember="once"
    )
    QuestionRequestRepository.resolve(
        resolved_question, answers=["yes"], status="answered"
    )

    result = interactions.list_pending_interactions(
        root.id, include_descendants=include_descendants
    )
    expected_permissions = (
        [root_permission, child_permission]
        if include_descendants
        else [root_permission]
    )
    expected_questions = (
        [root_question, child_question] if include_descendants else [root_question]
    )
    assert [row["request_id"] for row in result.permissions] == [
        str(row.id) for row in expected_permissions
    ]
    assert [row["request_id"] for row in result.questions] == [
        str(row.id) for row in expected_questions
    ]
    assert result.permissions[0] == {
        "request_id": str(root_permission.id),
        "session_id": str(root.id),
        "workspace_id": str(root.workspace_id),
        "tool": "bash",
        "pattern": "pwd",
        "title": "",
        "call_id": "call-1",
        "status": "pending",
        "agent_name": root.agent_name,
    }
    assert result.questions[0] == {
        "request_id": str(root_question.id),
        "session_id": str(root.id),
        "workspace_id": str(root.workspace_id),
        "questions": [{"question": "Go?"}],
        "call_id": "call-1",
        "status": "pending",
        "agent_name": root.agent_name,
    }
    if include_descendants:
        assert result.questions[-1]["agent_name"] == "explore"

    # No shared cache: gate resolutions, newly spawned children and renamed
    # agents must be reflected on the very next request.
    QuestionRequestRepository.resolve(root_question, answers=["yes"], status="answered")
    HarnessSession.objects.filter(pk=root.id).update(agent_name="renamed")
    new_question = _gates(_session_in(root, parent_id=child.id, agent_name="review"))[1]
    refreshed = interactions.list_pending_interactions(
        root.id, include_descendants=include_descendants
    )
    assert refreshed.permissions[0]["agent_name"] == "renamed"
    assert all(
        row["request_id"] != str(root_question.id) for row in refreshed.questions
    )
    assert (
        any(row["request_id"] == str(new_question.id) for row in refreshed.questions)
        == include_descendants
    )


def test_missing_session_stops_before_reading_gates(
    interactions: InteractionService,
    django_assert_num_queries: Any,
) -> None:
    """Unknown scope preserves NotFoundError and never reads unrelated gates."""
    with django_assert_num_queries(1), pytest.raises(NotFoundError):
        interactions.list_pending_interactions(uuid.uuid4(), include_descendants=True)
