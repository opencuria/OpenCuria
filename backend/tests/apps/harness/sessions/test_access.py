"""Characterize access rejection before orchestration can mutate a conversation."""

from __future__ import annotations

import uuid
from unittest.mock import Mock, create_autospec

import pytest

from apps.harness.contracts.runs import EditOptions, NewSession, StartRunOptions
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.harness.sessions.access import SessionAccessService
from common.exceptions import AuthenticationError
from tests.apps.harness.support.helpers import (
    make_service,
)


@pytest.mark.parametrize("engine", ["claude", "codex"])
@pytest.mark.parametrize(("owner_id", "user_id"), [(1, 2), (None, 1), (1, None)])
@pytest.mark.parametrize("action", ["start", "edit"])
async def test_external_session_rejects_nonowner_before_writing(
    engine: str, owner_id: int | None, user_id: int | None, action: str
) -> None:
    """Direct service callers must obey the same rule as REST and MCP callers."""
    session = HarnessSession(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        parent_id=None,
        harness_id=engine,
        created_by_id=owner_id,
    )
    sessions = create_autospec(HarnessSessionRepository)
    sessions.get_by_id.return_value = session
    messages = create_autospec(HarnessMessageRepository)
    service = HarnessService(
        sessions=sessions, messages=messages, workspace_admission=Mock()
    )
    expected = (
        "Only the session owner may use its external engine connection"
        if action == "start"
        else "Only the session owner may edit an external conversation"
    )

    if action == "start":
        attempt = service.start_run(session, "hello", StartRunOptions(user_id=user_id))
    else:
        attempt = service.edit_user_message(
            session.id,
            message_id=uuid.uuid4(),
            prompt="edit",
            options=EditOptions(user_id=user_id),
        )
    with pytest.raises(AuthenticationError) as caught:
        await attempt

    assert caught.value.message == expected
    assert caught.value.code == "authentication_error"
    assert messages.mock_calls == []
    assert not service.run_registry.records


@pytest.mark.parametrize("engine", ["native", "claude", "codex", "future-engine"])
@pytest.mark.parametrize(
    ("owner_id", "user_id", "matches"),
    [
        (1, 1, True),
        (1, "1", True),
        (1, 2, False),
        (None, 1, False),
        (1, None, False),
        (None, None, False),
    ],
)
def test_external_engine_requires_a_known_matching_owner(
    engine: str, owner_id: object | None, user_id: object | None, matches: bool
) -> None:
    """Native sessions remain usable without a personal account owner."""
    if engine == "native" or matches:
        SessionAccessService.require_external_owner(
            engine_id=engine, owner_id=owner_id, user_id=user_id
        )
    else:
        with pytest.raises(AuthenticationError) as caught:
            SessionAccessService.require_external_owner(
                engine_id=engine, owner_id=owner_id, user_id=user_id
            )
        assert caught.value.code == "authentication_error"


def test_user_promptability_depends_only_on_parentage() -> None:
    """Root conversations are user-addressable; subagents are internally driven."""
    SessionAccessService.require_user_promptable(None)
    with pytest.raises(
        ValueError, match=r"^Cannot send messages to a subagent session$"
    ):
        SessionAccessService.require_user_promptable(uuid.uuid4())


@pytest.mark.django_db(transaction=True)
def test_session_access_rejects_user_prompts_to_child(harness_workspace) -> None:
    """Users cannot prompt subagent child sessions; root sessions stay open."""
    service, _, _ = make_service()
    parent = service.create_session(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt="parent",
        ),
    )
    child = service.create_session(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.runner.organization_id,
            prompt="child",
            parent_id=parent.id,
        ),
    )
    SessionAccessService.require_user_promptable(parent.parent_id)
    with pytest.raises(ValueError, match="subagent"):
        SessionAccessService.require_user_promptable(child.parent_id)


@pytest.mark.parametrize(
    ("starter_id", "user_id", "manages", "allowed", "asked"),
    [
        (7, 7, False, True, False),
        (7, "7", False, True, False),
        (7, 8, True, True, True),
        (7, 8, False, False, True),
        (None, 8, True, True, True),
        (None, 8, False, False, True),
    ],
)
def test_a_chat_is_removed_by_its_starter_or_who_manages_the_workspace(
    starter_id: int | None, user_id: object, manages: bool, allowed: bool, asked: bool
) -> None:
    """Members who use a shared workspace delete their own chats only."""
    session = HarnessSession(id=uuid.uuid4(), created_by_id=starter_id)
    manages_workspace = Mock(return_value=manages)
    if allowed:
        SessionAccessService.require_removal(
            session, user_id=user_id, manages_workspace=manages_workspace
        )
    else:
        with pytest.raises(AuthenticationError, match="started this chat"):
            SessionAccessService.require_removal(
                session, user_id=user_id, manages_workspace=manages_workspace
            )
    assert manages_workspace.called is asked
