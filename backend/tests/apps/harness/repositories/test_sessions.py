"""Tests for persisting harness sessions, run reservations and edits."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import Mock

import pytest
from django.db import OperationalError, connection
from django.test.utils import CaptureQueriesContext

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.engine_transcripts import HarnessEngineRepository
from apps.harness.repositories.messages import HarnessMessageRepository as Messages
from apps.harness.repositories.parts import HarnessPartRepository as Parts
from apps.harness.repositories.sessions import EditedRunOptions
from apps.harness.repositories.sessions import HarnessSessionRepository as Sessions
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_member, create_workspace

pytestmark = pytest.mark.django_db


class Tree:
    """Sessions of one workspace (roots and children)."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace

    def session(self, **fields: Any) -> HarnessSession:
        return Sessions.create(
            workspace_id=self.workspace.id,
            organization_id=self.workspace.organization_id,
            **fields,
        )

    def child(self, parent: HarnessSession, **fields: Any) -> HarnessSession:
        return self.session(parent_id=parent.id, **fields)


@pytest.fixture
def tree(harness_workspace) -> Tree:
    return Tree(harness_workspace)


@pytest.fixture
def other_tree(harness_workspace) -> Tree:
    return Tree(
        create_workspace(
            runner=harness_workspace.runner,
            name="Other workspace",
            created_by=harness_workspace.created_by,
        )
    )


def _stored(session: HarnessSession) -> HarnessSession:
    return HarnessSession.objects.get(id=session.id)


def test_new_sessions_get_normalized_columns(tree) -> None:
    state = {"thread": "t-1"}

    session = tree.session(
        harness_id="  codex ",
        external_session_id=" ext-1 ",
        engine_state=state,
    )
    state["thread"] = "changed"

    stored = _stored(session)
    assert (stored.harness_id, stored.external_session_id) == ("codex", "ext-1")
    assert stored.engine_state == {"thread": "t-1"}
    assert (stored.mode, stored.agent_name, stored.title) == ("build", "build", "")
    assert _stored(tree.session()).harness_id == "native"


def test_two_creations_with_one_id_end_in_the_first_session(tree) -> None:
    chosen = uuid.uuid4()
    first = tree.session(id=chosen, title="First")
    assert first.id == chosen
    second = tree.session(id=chosen, title="Second")
    assert (second.id, second.title) == (chosen, "First")
    assert tree.session(id=None).id != chosen


def test_forks_are_fresh_roots(tree) -> None:
    fork = Sessions.create_fork(
        workspace_id=tree.workspace.id,
        organization_id=tree.workspace.organization_id,
        title="Fork",
    )

    stored = _stored(fork)
    assert stored.parent_id is None
    assert (stored.cost, stored.tokens, stored.last_read_at) == (0.0, {}, None)


def test_a_run_reservation_marks_one_idle_session_busy(tree) -> None:
    session = tree.session()

    assert Sessions.reserve_run(session.id) is True
    assert _stored(session).status == "busy"
    assert Sessions.reserve_run(session.id) is False


def test_a_scheduled_run_waits_for_other_busy_roots_of_the_workspace(
    tree, other_tree
) -> None:
    busy_root, scheduled = tree.session(), tree.session()
    Sessions.reserve_run(busy_root.id)
    busy_elsewhere = other_tree.session()
    Sessions.reserve_run(busy_elsewhere.id)

    assert Sessions.reserve_run(scheduled.id, scheduled=True) is False
    # A manual run never waits for another chat.
    assert Sessions.reserve_run(scheduled.id) is True

    busy_child_only = tree.child(busy_root)
    Sessions.mark_status(busy_root, "idle")
    Sessions.reserve_run(busy_child_only.id)
    later = tree.session()
    assert Sessions.reserve_run(later.id, scheduled=True) is False
    Sessions.mark_status(scheduled, "idle")
    assert Sessions.reserve_run(later.id, scheduled=True) is True
    other = other_tree.session()
    Sessions.mark_status(busy_elsewhere, "idle")
    assert Sessions.reserve_run(other.id, scheduled=True) is True


def _delete(tree: Tree, session: HarnessSession, release: bool = True) -> bool:
    return Sessions.delete_unstarted_root(
        session.id,
        workspace_id=tree.workspace.id,
        organization_id=tree.workspace.organization_id,
        release=lambda: release,
    )


def test_only_an_empty_idle_released_root_is_deleted(tree, other_tree) -> None:
    empty = tree.session()
    with_message = tree.session()
    Messages.create(session_id=with_message.id, role="user", content="hi")
    with_child = tree.session()
    child = tree.child(with_child)
    busy = tree.session()
    Sessions.mark_status(busy, "busy")
    kept = tree.session()

    assert _delete(tree, kept, release=False) is False
    assert _delete(other_tree, empty) is False
    for refused in (with_message, with_child, child, busy):
        assert _delete(tree, refused) is False
    assert _delete(tree, empty) is True
    remaining = set(HarnessSession.objects.values_list("id", flat=True))
    assert empty.id not in remaining
    assert {with_message.id, with_child.id, child.id, busy.id, kept.id} <= remaining


def test_lookups_by_id_and_workspace(tree, other_tree) -> None:
    session = tree.session()
    foreign = other_tree.session()

    assert Sessions.get_by_id(session.id) == session
    assert Sessions.get_by_id(uuid.uuid4()) is None
    assert Sessions.recipient_id(session.id) == tree.workspace.created_by_id
    assert Sessions.recipient_id(uuid.uuid4()) is None
    assert Sessions.get_for_workspace(session.id, tree.workspace.id) == session
    assert Sessions.get_for_workspace(foreign.id, tree.workspace.id) is None
    assert Sessions.list_for_workspace(tree.workspace.id) == [session]


@pytest.mark.parametrize(
    ("sharing", "starter_hears"),
    [
        (WorkspaceSharing.PRIVATE, False),
        (WorkspaceSharing.PREVIEWS, False),
        (WorkspaceSharing.USE, True),
        (WorkspaceSharing.MANAGE, True),
    ],
)
def test_recipient_is_the_starter_while_the_share_covers_use(
    tree, sharing: WorkspaceSharing, starter_hears: bool
) -> None:
    owner_id = tree.workspace.created_by_id
    member = create_member(tree.workspace.organization)
    mine = tree.session(created_by_id=owner_id)
    theirs = tree.session(created_by_id=member.id)
    Workspace.objects.filter(id=tree.workspace.id).update(sharing=sharing)

    assert Sessions.recipient_id(mine.id) == owner_id
    assert Sessions.recipient_id(theirs.id) == (
        member.id if starter_hears else owner_id
    )


def test_depth_counts_valid_ancestors_only(tree, other_tree) -> None:
    root = tree.session()
    child = tree.child(root)
    grandchild = tree.child(child)

    assert [Sessions.get_depth(s.id) for s in (root, child, grandchild)] == [0, 1, 2]

    cross_scope = other_tree.session(parent_id=root.id)
    with pytest.raises(ValueError, match="Invalid subagent session ancestry"):
        Sessions.get_depth(cross_scope.id)

    HarnessSession.objects.filter(id=root.id).update(parent_id=grandchild.id)
    with pytest.raises(ValueError, match="Cyclic"):
        Sessions.get_depth(child.id)


def test_descendants_are_listed_breadth_first(tree) -> None:
    root = tree.session()
    first, second = tree.child(root), tree.child(root)
    grandchild = tree.child(first)
    unrelated = tree.session()

    ids = Sessions.list_descendant_ids(root.id)

    assert ids[0] == root.id
    assert set(ids[1:3]) == {first.id, second.id}
    assert ids[3:] == [grandchild.id]
    assert unrelated.id not in ids
    HarnessSession.objects.filter(id=root.id).update(parent_id=grandchild.id)
    assert len(Sessions.list_descendant_ids(root.id)) == 4


def test_batch_reads(tree) -> None:
    plan = tree.session(agent_name="plan")
    build = tree.session()

    assert set(Sessions.list_by_ids([plan.id, build.id])) == {plan, build}
    assert Sessions.list_by_ids([]) == []
    assert Sessions.agent_names_by_ids([plan.id, build.id]) == {
        plan.id: "plan",
        build.id: "build",
    }
    assert Sessions.agent_names_by_ids([]) == {}


def test_busy_workspaces_count_roots_and_children(tree, other_tree) -> None:
    root = tree.session()
    child = tree.child(root)
    idle_elsewhere = other_tree.session()
    workspaces = [tree.workspace.id, other_tree.workspace.id]

    assert Sessions.busy_workspace_ids(workspaces) == set()
    Sessions.mark_status(child, "busy")
    assert Sessions.busy_workspace_ids(workspaces) == {tree.workspace.id}
    assert Sessions.has_busy_for_workspace(tree.workspace.id) is True
    assert Sessions.has_busy_for_workspace(idle_elsewhere.workspace_id) is False
    assert Sessions.busy_workspace_ids([]) == set()


def test_busy_computer_use_runs(tree) -> None:
    specialist = tree.session(agent_name="computeruse")
    root_using = tree.session()
    root_done = tree.session()
    idle_specialist = tree.session(agent_name="computeruse")
    for session in (specialist, root_using, root_done):
        Sessions.mark_status(session, "busy")
    old = Messages.create(session_id=root_done.id, role="assistant")
    Parts.create(
        message_id=old.id,
        type="tool",
        input={"tool": "mcp_computer-use_cua_repl_screenshot"},
    )
    Messages.create(session_id=root_done.id, role="assistant")
    current = Messages.create(session_id=root_using.id, role="assistant")
    Parts.create(
        message_id=current.id,
        type="tool",
        input={"tool": "mcp_computer-use_cua_repl_click"},
    )

    busy = Sessions.list_busy_computeruse_for_workspace(tree.workspace.id)

    assert busy == [specialist, root_using]
    assert idle_specialist not in busy


def test_conversation_lists_show_roots_newest_first_with_workspace_names(
    tree, other_tree
) -> None:
    older, newer = tree.session(), other_tree.session()
    tree.child(older)
    Messages.create(session_id=newer.id, role="user", content="latest")
    workspaces = [tree.workspace.id, other_tree.workspace.id]

    rows = Sessions.list_for_workspaces(workspaces)

    assert rows == [newer, older]
    assert [row.workspace_name for row in rows] == [
        "Other workspace",
        "Harness Workspace",
    ]
    assert Sessions.list_for_workspaces([]) == []


def test_ancestors_cover_every_level_above_and_nothing_beside(tree) -> None:
    root = tree.session()
    child, sibling = tree.child(root), tree.child(root)
    grandchild = tree.child(child)

    assert Sessions.with_ancestors({grandchild.id}) == {
        grandchild.id,
        child.id,
        root.id,
    }
    assert Sessions.with_ancestors({sibling.id, root.id}) == {sibling.id, root.id}
    with CaptureQueriesContext(connection) as queries:
        assert Sessions.with_ancestors(set()) == set()
    assert len(queries) == 0


def test_root_lookup_ends_on_cyclic_ancestry(tree) -> None:
    root = tree.session()
    child = tree.child(root)
    grandchild = tree.child(child)

    assert Sessions.get_root_id(grandchild) == root.id
    assert Sessions.get_root_id(root) == root.id
    HarnessSession.objects.filter(id=root.id).update(parent_id=grandchild.id)
    # child -> root -> grandchild -> child: the walk stops before repeating.
    assert Sessions.get_root_id(_stored(child)) == grandchild.id


def test_read_and_unread_marks(tree) -> None:
    session = tree.session()

    Sessions.mark_unread(session)
    assert _stored(session).manual_unread_at is not None
    Sessions.mark_read(session)

    stored = _stored(session)
    assert stored.last_read_at is not None
    assert stored.manual_unread_at is None


def test_titles_are_trimmed_and_generated_titles_never_override_a_rename(tree) -> None:
    session = tree.session(title="first prompt")

    assert Sessions.set_generated_title(session.id, "first prompt", "  Fix the bug ")
    assert _stored(session).title == "Fix the bug"
    Sessions.set_title(session, "  " + "x" * 300)
    assert _stored(session).title == "x" * 255
    assert not Sessions.set_generated_title(session.id, "first prompt", "Late title")
    assert _stored(session).title == "x" * 255


def test_summaries_apply_only_to_the_latest_settled_turn(tree) -> None:
    session = tree.session()
    first = Messages.create(session_id=session.id, role="assistant")
    latest = Messages.create(session_id=session.id, role="assistant")

    assert not Sessions.set_summary_for_turn(session.id, first.id, "outdated")
    assert Sessions.set_summary_for_turn(session.id, latest.id, " " + "s" * 250)
    assert _stored(session).summary == "s" * 200
    Sessions.mark_status(session, "busy")
    assert not Sessions.set_summary_for_turn(session.id, latest.id, "while busy")
    Sessions.clear_summary(session.id)
    assert _stored(session).summary == ""


def test_run_option_setters(tree) -> None:
    session = tree.session(agent_name="computeruse", mode="build")

    Sessions.set_mode(session, "explore")
    assert (_stored(session).mode, _stored(session).agent_name) == (
        "explore",
        "computeruse",
    )
    Sessions.set_mode(session, "plan")
    assert (_stored(session).mode, _stored(session).agent_name) == ("plan", "plan")
    Sessions.set_model(session, " openrouter/m ")
    Sessions.set_reasoning_effort(session, " high ")
    stored = _stored(session)
    assert (stored.model, stored.reasoning_effort) == ("openrouter/m", "high")


def test_session_usage_accumulates(tree) -> None:
    session = tree.session()

    Sessions.add_usage(
        session, cost=1.5, prompt_tokens=2, completion_tokens=3, total_tokens=5
    )
    Sessions.add_usage(session, cost=0.5, total_tokens=1)

    stored = _stored(session)
    assert stored.cost == 2.0
    assert stored.tokens == {"prompt": 2, "completion": 3, "total": 6}


def test_usage_that_could_not_be_stored_counts_once(tree, monkeypatch) -> None:
    session = tree.session()
    save = Mock(side_effect=OperationalError("server closed the connection"))
    with monkeypatch.context() as outage:
        outage.setattr(HarnessSession, "save", save)
        with pytest.raises(OperationalError):
            Sessions.add_usage(session, cost=1.5, total_tokens=5)

    Sessions.add_usage(session, cost=1.5, total_tokens=5)

    assert _stored(session).cost == 1.5
    assert _stored(session).tokens["total"] == 5


def _gates(session: HarnessSession, message_id: uuid.UUID | None) -> tuple[Any, Any]:
    scope: dict[str, Any] = {
        "organization_id": session.organization_id,
        "session_id": session.id,
        "message_id": message_id,
    }
    permission = PermissionRequest.objects.create(tool="bash", pattern="ls", **scope)
    question = QuestionRequest.objects.create(questions=[{"q": "?"}], **scope)
    return permission, question


def test_an_admitted_edit_replaces_the_suffix_and_rejects_its_gates(tree) -> None:
    session = tree.session(model="old", summary="old summary")
    kept = Messages.create(session_id=session.id, role="user", content="kept")
    failed = Messages.create(session_id=session.id, role="assistant")
    Messages.complete(failed, error="boom")
    suffix = Messages.create(session_id=session.id, role="assistant")
    child = tree.child(session)
    suffix_permission, suffix_question = _gates(session, suffix.id)
    loose_permission, _loose_question = _gates(session, None)
    kept_permission, kept_question = _gates(session, kept.id)
    session.mode, session.agent_name = "plan", "plan"

    permissions, questions = Sessions.commit_message_edit(
        session,
        suffix_ids=[suffix.id],
        child_ids=[child.id],
        options=EditedRunOptions(model="new", reasoning_effort="low"),
    )

    assert set(permissions) == {suffix_permission.id, loose_permission.id}
    assert len(questions) == 2
    assert suffix_question.id in questions
    assert PermissionRequest.objects.get(id=suffix_permission.id).status == "rejected"
    assert QuestionRequest.objects.get(id=suffix_question.id).status == "rejected"
    assert PermissionRequest.objects.get(id=kept_permission.id).status == "pending"
    assert QuestionRequest.objects.get(id=kept_question.id).status == "pending"
    assert list(HarnessMessage.objects.filter(session_id=session.id)) == [kept, failed]
    assert not HarnessSession.objects.filter(id=child.id).exists()
    stored = _stored(session)
    assert (stored.mode, stored.agent_name) == ("plan", "plan")
    assert (stored.model, stored.reasoning_effort, stored.summary) == ("new", "low", "")
    assert HarnessMessage.objects.get(id=failed.id).notice_dismissed_at is not None


def test_an_edit_of_an_external_session_restarts_its_engine(tree) -> None:
    session = tree.session(harness_id="claude", external_session_id="ext-1")
    HarnessEngineRepository.append_transcript_entries(
        session.id, external_session_id="ext-1", subpath="", entries=[{"type": "x"}]
    )

    Sessions.commit_message_edit(
        session,
        suffix_ids=[],
        child_ids=[],
        options=EditedRunOptions(
            model="m", reasoning_effort="", engine_state={"provider": "p"}
        ),
    )

    stored = _stored(session)
    assert (stored.external_session_id, stored.engine_state) == ("", {"provider": "p"})
    assert (
        HarnessEngineRepository.list_transcript_entries(
            session.id, external_session_id="ext-1"
        )
        == []
    )


def test_a_native_edit_keeps_its_engine_fields(tree) -> None:
    session = tree.session(external_session_id="kept", engine_state={"a": 1})

    Sessions.commit_message_edit(
        session,
        suffix_ids=[],
        child_ids=[],
        options=EditedRunOptions(model="m", reasoning_effort="", engine_state={}),
    )

    stored = _stored(session)
    assert (stored.external_session_id, stored.engine_state) == ("kept", {"a": 1})


def test_delete_removes_the_session(tree) -> None:
    session = tree.session()

    Sessions.delete(session)

    assert not HarnessSession.objects.filter(id=session.id).exists()


@pytest.mark.django_db
def test_stop_automation_finds_only_current_busy_desktop_runs(harness_workspace):
    """Root plugin usage participates in stop automation, without old-turn matches."""
    from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
    from apps.harness.repositories.sessions import HarnessSessionRepository

    workspace = harness_workspace

    def session(agent="build", status="busy"):
        return HarnessSession.objects.create(
            workspace=workspace,
            organization_id=workspace.organization_id,
            created_by=workspace.created_by,
            agent_name=agent,
            status=status,
        )

    def message(owner, position, tool):
        assistant = HarnessMessage.objects.create(
            session=owner, role="assistant", position=position
        )
        HarnessPart.objects.create(
            message=assistant, type="tool", position=0, input={"tool": tool}
        )

    stale = session()
    message(stale, 0, "mcp_computer-use_cua_repl_js")
    message(stale, 1, "read")
    current = session()
    message(current, 0, "mcp_computer-use_cua_repl_js")
    specialist = session("computeruse")
    idle = session(status="idle")
    message(idle, 0, "mcp_computer-use_cua_repl_js")
    assert {
        row.id
        for row in HarnessSessionRepository.list_busy_computeruse_for_workspace(
            workspace.id
        )
    } == {current.id, specialist.id}
