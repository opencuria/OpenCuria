"""Characterize saved-conversation mutations independently of agent execution."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
import structlog
from asgiref.sync import sync_to_async

from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.events import (
    ConversationEvents,
    conversation_deleted,
    conversation_read,
)
from apps.runners.models.workspaces import Workspace
from common import realtime
from common.exceptions import NotFoundError
from common.workspace_sharing import WorkspaceSharing
from tests.apps.harness.support.helpers import stored_session
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("action", ["mark_session_read", "mark_session_unread"])
@pytest.mark.parametrize("is_child", [False, True], ids=["root", "child"])
def test_read_mutations_notify_after_persistence(
    harness_workspace, action: str, is_child: bool
) -> None:
    """Only root read changes publish, after the updated flag is visible."""
    root = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
    )
    session = (
        HarnessSessionRepository.create(
            workspace_id=root.workspace_id,
            organization_id=root.organization_id,
            parent_id=root.id,
        )
        if is_child
        else root
    )
    emitted = []

    async def emit(event: str, data: dict[str, Any], workspace_id: str) -> None:
        stored = await sync_to_async(stored_session)(session.id)
        if action == "mark_session_read":
            assert stored.last_read_at is not None
            assert stored.manual_unread_at is None
        else:
            assert stored.manual_unread_at is not None
        emitted.append((event, data))

    service = ConversationService(events=ConversationEvents(emit=emit))
    updated = getattr(service, action)(session.id)

    assert updated.id == session.id
    assert emitted == (
        []
        if is_child
        else [
            (
                "harness.conversations_changed",
                {"workspace_id": str(harness_workspace.id)},
            )
        ]
    )


@pytest.mark.parametrize("action", ["mark_session_read", "mark_session_unread"])
@pytest.mark.parametrize("is_child", [False, True], ids=["root", "child"])
def test_reading_a_root_tells_the_apps_built_on_the_harness(
    harness_workspace, action: str, is_child: bool
) -> None:
    """Consumers (mobile Live Activities) learn of reads after they persist."""
    root = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
    )
    session = (
        HarnessSessionRepository.create(
            workspace_id=root.workspace_id,
            organization_id=root.organization_id,
            parent_id=root.id,
        )
        if is_child
        else root
    )
    received = []

    def receiver(sender: object, session_id: uuid.UUID, **kwargs: object) -> None:
        assert stored_session(session_id).last_read_at
        received.append(session_id)

    conversation_read.connect(receiver, dispatch_uid="test-read-receiver")
    try:
        service = ConversationService(events=ConversationEvents(emit=AsyncMock()))
        getattr(service, action)(session.id)
    finally:
        conversation_read.disconnect(dispatch_uid="test-read-receiver")

    expected = action == "mark_session_read" and not is_child
    assert received == ([root.id] if expected else [])


def test_a_failing_read_receiver_keeps_the_read(harness_workspace) -> None:
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
    )

    def fail(sender: object, **kwargs: object) -> None:
        raise RuntimeError("consumer unavailable")

    conversation_read.connect(fail, dispatch_uid="test-failing-read-receiver")
    try:
        with structlog.testing.capture_logs() as logs:
            ConversationService(
                events=ConversationEvents(emit=AsyncMock())
            ).mark_session_read(session.id)
    finally:
        conversation_read.disconnect(dispatch_uid="test-failing-read-receiver")

    assert stored_session(session.id).last_read_at is not None
    assert [log["event"] for log in logs] == ["conversation_read_receiver_failed"]


@pytest.mark.django_db(transaction=True)
async def test_deleting_a_root_tells_the_apps_built_on_the_harness(
    harness_workspace, monkeypatch
) -> None:
    """Consumers learn of deleted root chats, with their recipient, once gone."""
    from apps.harness.mcp_client.session_host import session_hosts
    from apps.harness.services import HarnessService

    org_id = harness_workspace.runner.organization_id
    root = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=harness_workspace.id, organization_id=org_id
    )
    child = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=harness_workspace.id, organization_id=org_id, parent_id=root.id
    )
    received = []

    def receiver(sender: object, session_id: uuid.UUID, **kwargs: object) -> None:
        assert HarnessSessionRepository.get_by_id(session_id) is None
        received.append((session_id, kwargs["organization_id"], kwargs["recipient_id"]))

    async def emit(event: str, data: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(session_hosts, "close_sessions", AsyncMock())
    conversation_deleted.connect(receiver, dispatch_uid="test-delete-receiver")
    try:
        service = HarnessService(emit=emit)
        await service.delete_session(child.id)
        assert received == []
        service.run_registry.request_abort(str(root.id))
        await service.delete_session(root.id)
    finally:
        conversation_deleted.disconnect(dispatch_uid="test-delete-receiver")

    assert received == [(root.id, org_id, harness_workspace.created_by_id)]
    # The deleted chat leaves no run state behind.
    assert service.run_registry.get(str(root.id)) is None


@pytest.mark.parametrize(
    ("sharing", "starter_hears"),
    [(WorkspaceSharing.USE, True), (WorkspaceSharing.PREVIEWS, False)],
)
@pytest.mark.django_db(transaction=True)
async def test_deleted_member_chats_name_whoever_heard_about_them(
    harness_workspace, monkeypatch, sharing: str, starter_hears: bool
) -> None:
    """A member's chat in a shared workspace was theirs while they may use it."""
    from apps.harness.mcp_client.session_host import session_hosts
    from apps.harness.services import HarnessService

    org_id = harness_workspace.runner.organization_id
    owner_id = harness_workspace.created_by_id

    def prepare() -> tuple[int, uuid.UUID]:
        member = create_member(harness_workspace.runner.organization)
        Workspace.objects.filter(id=harness_workspace.id).update(sharing=sharing)
        root = HarnessSessionRepository.create(
            workspace_id=harness_workspace.id,
            organization_id=org_id,
            created_by_id=member.id,
        )
        return member.id, root.id

    member_id, root_id = await sync_to_async(prepare)()
    received = []

    def receiver(sender: object, session_id: uuid.UUID, **kwargs: object) -> None:
        received.append((session_id, kwargs["recipient_id"]))

    async def emit(event: str, data: dict[str, Any]) -> None:
        return None

    monkeypatch.setattr(session_hosts, "close_sessions", AsyncMock())
    conversation_deleted.connect(receiver, dispatch_uid="test-member-delete")
    try:
        await HarnessService(emit=emit).delete_session(root_id)
    finally:
        conversation_deleted.disconnect(dispatch_uid="test-member-delete")

    assert received == [(root_id, member_id if starter_hears else owner_id)]


@pytest.mark.parametrize(
    "action", ["mark_session_read", "mark_session_unread", "dismiss_notice"]
)
def test_missing_conversation_preserves_not_found_contract(action: str) -> None:
    """Navigation mutations identify a missing session before its message."""
    session_id = uuid.uuid4()
    args = (session_id, uuid.uuid4()) if action == "dismiss_notice" else (session_id,)

    with pytest.raises(NotFoundError) as error:
        getattr(ConversationService(), action)(*args)

    assert error.value.message == f"HarnessSession '{session_id}' not found"


def test_notification_transport_failure_keeps_read_mutation(
    harness_workspace, monkeypatch
) -> None:
    """Unavailable fan-out must not undo a persisted navigation action."""
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
    )
    attempted = []

    async def fail(event: str, data: dict[str, Any], workspace_id: str) -> None:
        attempted.append((event, data, workspace_id))
        raise RuntimeError("transport unavailable")

    monkeypatch.setattr(realtime, "emit_to_frontend", fail)
    ConversationService().mark_session_read(session.id)

    stored = stored_session(session.id)
    assert stored.last_read_at is not None
    assert attempted == [
        (
            "harness.conversations_changed",
            {"workspace_id": str(session.workspace_id)},
            str(session.workspace_id),
        )
    ]


@pytest.mark.parametrize(
    ("state", "releases", "deleted"),
    [
        ("empty", True, True),
        ("empty", False, False),
        ("message", True, False),
        ("child", True, False),
        ("busy", True, False),
    ],
)
def test_discard_unstarted_deletes_only_empty_idle_roots_its_creator_releases(
    harness_workspace, state: str, releases: bool, deleted: bool
) -> None:
    """The creator's release runs under admission locks after harness checks."""
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
    )
    if state == "message":
        HarnessMessageRepository.create(
            session_id=session.id, role="user", content="Real chat"
        )
    elif state == "child":
        HarnessSessionRepository.create(
            workspace_id=session.workspace_id,
            organization_id=session.organization_id,
            parent_id=session.id,
        )
    elif state == "busy":
        HarnessSessionRepository.mark_status(session, "busy")
    released = []

    def release() -> bool:
        released.append(session.id)
        return releases

    assert (
        ConversationService().discard_unstarted(
            session.id,
            workspace_id=session.workspace_id,
            organization_id=session.organization_id,
            release=release,
        )
        is deleted
    )
    assert (HarnessSessionRepository.get_by_id(session.id) is None) is deleted
    assert released == ([session.id] if state == "empty" else [])
