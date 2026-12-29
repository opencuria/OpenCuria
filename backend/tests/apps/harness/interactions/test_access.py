"""Only the member whose run asks may answer it."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from apps.harness.interactions.access import InteractionAccessService
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.engine_runs import HarnessRunRepository
from common.exceptions import AuthenticationError
from tests.apps.accounts.factories import create_user
from tests.apps.harness.support.helpers import create_session

pytestmark = pytest.mark.django_db


@pytest.fixture
def asked(harness_workspace: Any) -> dict[str, Any]:
    """Return the fields of a request that an assistant message asks."""
    chat = create_session(harness_workspace)
    message = HarnessMessage.objects.create(session=chat, role="assistant")
    return {
        "organization_id": harness_workspace.organization_id,
        "workspace_id": harness_workspace.id,
        "session_id": chat.id,
        "message_id": message.id,
    }


def _require_answerer(kind: str, asked: dict[str, Any], user_id: int) -> None:
    """Store a request of *kind* and check *user_id* against it."""
    access = InteractionAccessService()
    if kind == "permission":
        request = PermissionRequest.objects.create(**asked, tool="bash", pattern="ls")
        access.require_permission_answerer(request.id, user_id)
    else:
        question = QuestionRequest.objects.create(
            **asked, questions=[{"question": "?"}]
        )
        access.require_question_answerer(question.id, user_id)


@pytest.mark.parametrize("kind", ["permission", "question"])
def test_only_the_member_whose_run_asks_may_answer(
    asked: dict[str, Any], kind: str
) -> None:
    starter, other = create_user("starter@example.com"), create_user("b@example.com")
    HarnessRunRepository.create_attempt(
        session_id=asked["session_id"],
        assistant_message_id=asked["message_id"],
        user_id=starter.id,
    )

    _require_answerer(kind, asked, starter.id)
    with pytest.raises(AuthenticationError, match="started this run"):
        _require_answerer(kind, asked, other.id)


@pytest.mark.parametrize("kind", ["permission", "question"])
def test_a_run_without_a_user_can_be_answered_by_whoever_uses_the_chat(
    asked: dict[str, Any], kind: str
) -> None:
    member = create_user("member@example.com")
    _require_answerer(kind, asked, member.id)
    HarnessRunRepository.create_attempt(
        session_id=asked["session_id"],
        assistant_message_id=asked["message_id"],
        user_id=None,
    )
    _require_answerer(kind, asked, member.id)


def test_unknown_requests_are_left_to_the_resolver() -> None:
    access = InteractionAccessService()
    access.require_permission_answerer(uuid.uuid4(), 1)
    access.require_question_answerer(uuid.uuid4(), 1)
