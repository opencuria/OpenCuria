"""Activity reads stay bounded while preserving root, turn and gate semantics."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone
from typing_extensions import override

from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.activity import ConversationActivityRepository
from apps.harness.sessions.activity import (
    AssistantActivity,
    ConversationActivity,
    ConversationActivityService,
    RunSteps,
)
from apps.harness.todos.models import Todo
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db


def test_activity_uses_latest_assistant_position_and_preserves_root_order(
    harness_workspace: Workspace,
    django_assert_num_queries: Callable[[int], AbstractContextManager[Any]],
) -> None:
    """Missing assistants stay active; newer users cannot hide completed turns."""
    org_id = harness_workspace.organization_id
    roots = [
        HarnessSession(
            workspace=harness_workspace, organization_id=org_id, status="busy"
        )
        for _ in range(3)
    ]
    HarnessSession.objects.bulk_create(roots)
    completed = timezone.now()
    old = completed - timedelta(days=1)
    for index, root in enumerate(roots):
        HarnessSession.objects.filter(id=root.id).update(
            updated_at=old + timedelta(minutes=index)
        )
    first = HarnessMessage.objects.create(
        session=roots[0], role="assistant", position=0, completed_at=completed
    )
    latest = HarnessMessage.objects.create(
        session=roots[0], role="assistant", position=1
    )
    # Creation timestamps deliberately disagree with the durable turn order.
    HarnessMessage.objects.filter(id=latest.id).update(created_at=old)
    HarnessMessage.objects.filter(id=first.id).update(created_at=completed)
    HarnessMessage.objects.create(
        session=roots[1], role="assistant", position=0, completed_at=completed
    )
    HarnessMessage.objects.create(session=roots[1], role="user", position=1)
    activity = ConversationActivityService()
    with django_assert_num_queries(4):
        rows = activity.active_rows(org_id, harness_workspace.created_by_id)
    assert [(row.conversation.id, row.phase) for row in rows] == [
        (roots[2].id, "running"),
        (roots[0].id, "running"),
    ]
    assert [row.started_at for row in rows] == [None, old]
    # No cross-call cache: completion and later admission are visible immediately.
    HarnessMessage.objects.filter(id=latest.id).update(completed_at=completed)
    assert [
        row.conversation.id
        for row in activity.active_rows(org_id, harness_workspace.created_by_id)
    ] == [roots[2].id]
    HarnessMessage.objects.create(session=roots[0], role="assistant", position=2)
    assert len(activity.active_rows(org_id, harness_workspace.created_by_id)) == 2


def test_steps_are_the_to_dos_of_the_current_turn(harness_workspace: Workspace) -> None:
    """A list an earlier turn left behind says nothing about this one."""
    org_id, owner = harness_workspace.organization_id, harness_workspace.created_by_id
    session = HarnessSession.objects.create(
        workspace=harness_workspace, organization_id=org_id, status="busy"
    )
    old = Todo.objects.create(session=session, content="Old", status="completed")
    turn = HarnessMessage.objects.create(session=session, role="assistant")
    Todo.objects.filter(id=old.id).update(
        created_at=turn.created_at - timedelta(seconds=1)
    )
    activity = ConversationActivityService()

    def steps() -> RunSteps | None:
        (row,) = activity.active_rows(org_id, owner)
        return row.steps

    assert steps() is None
    for status in ("completed", "in_progress", "pending", "cancelled"):
        Todo.objects.create(session=session, content="Step", status=status)
    assert steps() == RunSteps(done=1, total=3)


def test_a_run_counts_as_read_once_opened_after_it_finished(
    harness_workspace: Workspace,
) -> None:
    org_id, owner = harness_workspace.organization_id, harness_workspace.created_by_id
    now = timezone.now()
    session = HarnessSession.objects.create(
        workspace=harness_workspace,
        organization_id=org_id,
        last_read_at=now - timedelta(minutes=2),
    )
    HarnessMessage.objects.create(
        session=session, role="assistant", completed_at=now - timedelta(minutes=1)
    )
    activity = ConversationActivityService()
    since = now - timedelta(hours=1)
    assert not _assistant(activity.source(session.id)).is_read
    (unread,) = activity.finished_rows(org_id, owner, since=since)
    assert unread.read_at is None

    HarnessSession.objects.filter(id=session.id).update(last_read_at=now)
    assert _assistant(activity.source(session.id)).is_read
    assert activity.finished_rows(org_id, owner, since=since) == []
    (read,) = activity.finished_rows(
        org_id, owner, since=since, read_since=now - timedelta(minutes=3)
    )
    assert read.read_at == now


def test_activity_goes_to_the_starter_while_the_share_covers_use(
    harness_workspace: Workspace,
) -> None:
    """A member's chat in a shared workspace is theirs to hear about.

    Once the share no longer covers use, the workspace owner hears about it.
    """
    org_id = harness_workspace.organization_id
    owner = harness_workspace.created_by_id
    member = create_member(harness_workspace.organization).id
    running = HarnessSession.objects.create(
        workspace=harness_workspace,
        organization_id=org_id,
        status="busy",
        created_by_id=member,
    )
    finished = HarnessSession.objects.create(
        workspace=harness_workspace, organization_id=org_id, created_by_id=member
    )
    completed = timezone.now()
    HarnessMessage.objects.create(
        session=finished, role="assistant", completed_at=completed, finish="stop"
    )
    since = completed - timedelta(minutes=1)
    activity = ConversationActivityService()

    def heard(user_id: int) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
        return (
            [row.conversation.id for row in activity.active_rows(org_id, user_id)],
            [
                row.conversation.id
                for row in activity.finished_rows(org_id, user_id, since=since)
            ],
        )

    Workspace.objects.filter(pk=harness_workspace.id).update(
        sharing=WorkspaceSharing.USE
    )
    assert heard(member) == ([running.id], [finished.id])
    assert heard(owner) == ([], [])
    source = activity.source(running.id)
    assert source is not None
    assert source[0].recipient_id == member

    Workspace.objects.filter(pk=harness_workspace.id).update(
        sharing=WorkspaceSharing.PREVIEWS
    )
    assert heard(member) == ([], [])
    assert heard(owner) == ([running.id], [finished.id])
    source = activity.source(running.id)
    assert source is not None
    assert source[0].recipient_id == owner


def _assistant(
    source: tuple[ConversationActivity, AssistantActivity | None] | None,
) -> AssistantActivity:
    assert source is not None
    assert source[1] is not None
    return source[1]


def test_batch_ancestry_rejects_cycles_and_missing_links() -> None:
    """Converging paths are read once and invalid graphs never gain a root."""
    root, child, grandchild, cycle_a, cycle_b, orphan, missing = [
        uuid.uuid4() for _ in range(7)
    ]
    parents = {
        root: None,
        child: root,
        grandchild: child,
        cycle_a: cycle_b,
        cycle_b: cycle_a,
        orphan: missing,
    }

    calls: list[set[uuid.UUID]] = []

    class Repository(ConversationActivityRepository):
        @staticmethod
        @override
        def session_parents(
            session_ids: set[uuid.UUID],
        ) -> dict[uuid.UUID, uuid.UUID | None]:
            calls.append(session_ids)
            return {key: parents[key] for key in session_ids if key in parents}

    activity = ConversationActivityService(repository=Repository)
    assert activity._root_ids({child, grandchild, cycle_a, orphan}) == {
        child: root,
        grandchild: root,
        cycle_a: None,
        orphan: None,
    }
    assert len(calls) == 2
    assert sum(map(len, calls)) == len(set().union(*calls))
    assert activity.root_id(grandchild) == root
    assert activity.root_id(cycle_b) is None
    assert activity.root_id(missing) is None
    parents[child] = None
    assert activity.root_id(grandchild) == child


def test_activity_metadata_revalidates_ownership_and_outcome(
    harness_workspace: Workspace,
    django_assert_num_queries: Callable[[int], AbstractContextManager[Any]],
) -> None:
    """Narrow projections still observe completion and workspace reassignment."""
    from apps.organizations.models import Organization

    org_id = harness_workspace.organization_id
    session = HarnessSession.objects.create(
        workspace=harness_workspace, organization_id=org_id, status="busy"
    )
    message = HarnessMessage.objects.create(session=session, role="assistant")
    activity = ConversationActivityService()
    assert _assistant(activity.source(session.id)).completed_at is None
    completed = timezone.now()
    HarnessMessage.objects.filter(pk=message.id).update(
        completed_at=completed, finish="error", error="Provider failed"
    )
    for result in (activity.source(session.id), activity.message_source(message.id)):
        assert _assistant(result).completed_at == completed
        assert _assistant(result).phase == "error"
    assert activity.active_rows(org_id, harness_workspace.created_by_id) == []
    since = completed - timedelta(minutes=30)
    with django_assert_num_queries(1):
        (finished,) = activity.finished_rows(
            org_id, harness_workspace.created_by_id, since=since
        )
    assert (finished.conversation.id, finished.phase) == (session.id, "error")
    assert finished.finished_at == completed

    foreign_org = Organization.objects.create(name="Foreign", slug="foreign-activity")
    Workspace.objects.filter(pk=harness_workspace.id).update(organization=foreign_org)
    assert activity.source(session.id) is None
    assert activity.message_source(message.id) is None
    assert activity.active_rows(org_id, harness_workspace.created_by_id) == []
    assert (
        activity.finished_rows(org_id, harness_workspace.created_by_id, since=since)
        == []
    )
