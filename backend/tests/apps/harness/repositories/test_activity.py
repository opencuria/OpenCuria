"""Tests for the persisted conversation and gate reads of the activity service."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

import pytest
from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.activity import ConversationActivityRepository
from apps.harness.todos.models import Todo
from apps.organizations.models import Organization
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db

Repo = ConversationActivityRepository


def _session(workspace, **fields) -> HarnessSession:
    values = {"organization_id": workspace.organization_id, **fields}
    return HarnessSession.objects.create(workspace=workspace, **values)


def _answer(session, position: int, completed=None, **fields) -> HarnessMessage:
    return HarnessMessage.objects.create(
        session=session,
        role="assistant",
        position=position,
        completed_at=completed,
        **fields,
    )


def test_only_roots_of_their_own_organization_load(harness_workspace) -> None:
    root = _session(harness_workspace, title="Root")
    child = _session(harness_workspace, parent=root)
    moved = _session(harness_workspace, organization_id=uuid.uuid4())
    loaded = Repo.root_session(root.id)
    assert loaded == root
    assert loaded is not None
    assert loaded.workspace.name == harness_workspace.name
    assert Repo.root_session(child.id) is None
    assert Repo.root_session(moved.id) is None


def test_latest_assistant_turns_include_unfinished_ones(harness_workspace) -> None:
    session = _session(harness_workspace)
    HarnessMessage.objects.create(session=session, role="user", position=5)
    _answer(session, 1, timezone.now())
    latest = _answer(session, 3)
    assert Repo.latest_assistant(session.id) == latest
    assert Repo.root_message(latest.id) == latest
    child = _session(harness_workspace, parent=session)
    assert Repo.root_message(_answer(child, 0).id) is None
    user_message = HarnessMessage.objects.get(session=session, role="user")
    assert Repo.root_message(user_message.id) is None


def test_session_parents_name_one_ancestry_frontier(harness_workspace) -> None:
    root = _session(harness_workspace)
    child = _session(harness_workspace, parent=root)
    assert Repo.session_parents({root.id, child.id, uuid.uuid4()}) == {
        root.id: None,
        child.id: root.id,
    }


def test_busy_roots_are_the_owners_with_their_latest_completion(
    harness_workspace,
) -> None:
    org = harness_workspace.organization_id
    owner = harness_workspace.created_by_id
    idle = _session(harness_workspace)
    busy = _session(harness_workspace, status="busy")
    _session(harness_workspace, status="busy", parent=busy)
    done = timezone.now()
    _answer(busy, 0, done - timedelta(minutes=1))
    _answer(busy, 1, done)
    rows = Repo.busy_roots(org, owner)
    assert [row.id for row in rows] == [busy.id]
    assert rows[0].latest_assistant_completed_at == done
    assert idle.id not in {row.id for row in rows}
    assert Repo.busy_roots(org, owner + 1000) == []


def test_roots_load_for_their_starter_and_the_workspace_owner(
    harness_workspace,
) -> None:
    """Members' roots in shared workspaces load for them; the service filters."""
    org = harness_workspace.organization_id
    owner = harness_workspace.created_by_id
    member = create_member(harness_workspace.organization).id
    done = timezone.now()
    theirs = _session(harness_workspace, status="busy", created_by_id=member)
    _answer(theirs, 0, done)
    owners = _session(harness_workspace, status="busy", created_by_id=owner)
    _answer(owners, 0, done)
    since = done - timedelta(minutes=1)

    assert [row.id for row in Repo.busy_roots(org, member)] == [theirs.id]
    assert {row.id for row in Repo.busy_roots(org, owner)} == {theirs.id, owners.id}
    assert [row.id for row in _finished(org, member, since)] == [theirs.id]
    (row,) = Repo.busy_roots(org, member)
    assert (row.created_by_id, row.workspace.sharing) == (
        member,
        WorkspaceSharing.PRIVATE,
    )


def _finished(
    org: uuid.UUID, user: int, since: datetime, read_since: datetime | None = None
) -> list[HarnessSession]:
    return Repo.finished_roots(org, user, since, read_since=read_since)


def test_finished_roots_skip_read_and_older_turns(harness_workspace) -> None:
    org = harness_workspace.organization_id
    owner = harness_workspace.created_by_id
    now = timezone.now()
    since = now - timedelta(hours=1)
    unread = _session(harness_workspace, title="unread")
    _answer(unread, 0, now - timedelta(minutes=5), finish="stop", error="")
    read = _session(harness_workspace, last_read_at=now)
    _answer(read, 0, now - timedelta(minutes=5))
    stale = _session(harness_workspace)
    _answer(stale, 0, now - timedelta(hours=2))
    reread_before = _session(harness_workspace, last_read_at=now - timedelta(hours=3))
    _answer(reread_before, 0, now - timedelta(minutes=1), finish="error", error="boom")
    rows = _finished(org, owner, since)
    assert [row.id for row in rows] == [reread_before.id, unread.id]
    assert (rows[0].latest_assistant_finish, rows[0].latest_assistant_error) == (
        "error",
        "boom",
    )
    # Those read a moment ago can be asked for as well.
    just_read = now - timedelta(minutes=3)
    assert {row.id for row in _finished(org, owner, since, just_read)} == {
        reread_before.id,
        unread.id,
        read.id,
    }
    assert read.id not in {row.id for row in _finished(org, owner, since, now)}


def test_todo_states_of_the_asked_sessions(harness_workspace) -> None:
    mine, other = _session(harness_workspace), _session(harness_workspace)
    todo = Todo.objects.create(session=mine, content="Step", status="completed")
    Todo.objects.create(session=other, content="Step")
    assert Repo.todo_states([mine.id]) == [(mine.id, "completed", todo.created_at)]


def test_pending_gates_count_for_busy_sessions_only(harness_workspace) -> None:
    org = harness_workspace.organization_id
    busy = _session(harness_workspace, status="busy")
    idle = _session(harness_workspace)
    for session in (busy, idle):
        PermissionRequest.objects.create(
            organization_id=org,
            workspace_id=harness_workspace.id,
            session_id=session.id,
            tool="bash",
            pattern="ls",
        )
        QuestionRequest.objects.create(
            organization_id=org,
            workspace_id=harness_workspace.id,
            session_id=session.id,
        )
    QuestionRequest.objects.create(
        organization_id=org, workspace_id=harness_workspace.id, session_id=busy.id
    )
    workspaces = [harness_workspace.id]
    assert set(Repo.pending_session_ids(org, workspaces, permissions=True)) == {busy.id}
    assert set(Repo.pending_session_ids(org, workspaces, permissions=False)) == {
        busy.id
    }
    other_org = Organization.objects.create(name="O", slug=f"o-{uuid.uuid4().hex[:8]}")
    assert Repo.pending_session_ids(other_org.id, workspaces, permissions=True) == []


def test_a_gate_is_checked_in_its_exact_scope(harness_workspace) -> None:
    org = harness_workspace.organization_id
    session = _session(harness_workspace)
    gate = QuestionRequest.objects.create(
        organization_id=org, workspace_id=harness_workspace.id, session_id=session.id
    )
    assert Repo.pending_gate(gate.id, org, harness_workspace.id, permissions=False)
    assert not Repo.pending_gate(gate.id, org, uuid.uuid4(), permissions=False)
    assert not Repo.pending_gate(
        gate.id, uuid.uuid4(), harness_workspace.id, permissions=False
    )
    assert not Repo.pending_gate(gate.id, org, harness_workspace.id, permissions=True)
    gate.status = "answered"
    gate.save()
    assert not Repo.pending_gate(gate.id, org, harness_workspace.id, permissions=False)


def test_repair_reads_take_recent_root_turns_and_busy_gates(harness_workspace) -> None:
    now = timezone.now()
    root = _session(harness_workspace, status="busy")
    child = _session(harness_workspace, parent=root)
    recent = _answer(root, 0, now)
    _answer(root, 1, now - timedelta(days=1))
    _answer(child, 0, now)
    assert Repo.recent_completions(now - timedelta(minutes=1)) == [recent.id]
    org = harness_workspace.organization_id
    fresh = PermissionRequest.objects.create(
        organization_id=org, session_id=root.id, tool="bash", pattern="ls"
    )
    idle = _session(harness_workspace)
    PermissionRequest.objects.create(
        organization_id=org, session_id=idle.id, tool="bash", pattern="ls"
    )
    pending = Repo.recent_pending_requests(now - timedelta(minutes=1), permissions=True)
    assert pending == [(fresh.id, root.id)]
    assert (
        Repo.recent_pending_requests(now + timedelta(minutes=1), permissions=True) == []
    )
