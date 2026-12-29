"""Clients repeat a decision whose answer they never got; it is made once."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.api import conversations as conversations_api
from apps.harness.api import sessions as sessions_api
from apps.harness.models.sessions import HarnessSession
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from tests.apps.harness.api.phone_fixtures import Phone
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db(transaction=True)
served = served_by(conversations_api, sessions_api)


def _ask(chat: uuid.UUID, kind: str) -> uuid.UUID:
    """Let the chat wait for an approval or an answer."""
    session = HarnessSession.objects.get(id=chat)
    where: Any = {
        "organization_id": session.organization_id,
        "workspace_id": session.workspace_id,
        "session_id": session.id,
    }
    if kind == "permissions":
        gate = PermissionRequestRepository.create(**where, tool="bash", pattern="ls")
        return gate.id
    questions: list[dict[str, object]] = [{"question": "Why?"}]
    return QuestionRequestRepository.create(**where, questions=questions).id


@pytest.mark.parametrize(
    ("kind", "decision", "outcome"),
    [
        (
            "permissions",
            {"response": "once"},
            {"decision": "allow", "remember": "once"},
        ),
        ("questions", {"answers": ["So"]}, {"status": "answered", "resumed": True}),
    ],
)
async def test_a_repeated_decision_is_answered_like_the_first(
    phone: Phone, kind: str, decision: dict[str, Any], outcome: dict[str, Any]
) -> None:
    chat = await phone.chat()
    await phone.send(chat, "message", uuid.uuid4())
    gate = await sync_to_async(_ask)(chat, kind)
    path = f"harness/sessions/{chat}/{kind}/{gate}"
    chosen = f"{path}?client_request_id={uuid.uuid4()}"
    answers = [await phone.post(chosen, **decision) for _ in range(2)]
    assert [answer.status_code for answer in answers] == [200, 200]
    assert [answer.json() for answer in answers] == [
        {"request_id": str(gate), **outcome}
    ] * 2
    # A decision of its own comes too late.
    assert (await phone.post(path, **decision)).status_code == 404
