"""Tests for fork_session and edit_user_message (service level).

Covers the M6 fork/edit flows with the FakeProvider pattern from
``test_harness_service.py``: no network, deterministic scripted steps.
"""

from __future__ import annotations

import asyncio
import threading
import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.runs import EditOptions, StartRunOptions
from apps.harness.models.sessions import HarnessMessage
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.providers.base import (
    Delta,
    Usage,
)
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.todos.models import Todo
from apps.harness.todos.repositories import TodoRepository
from apps.plugins.models import PluginSkill
from tests.apps.harness.engines.claude.service_fixtures import personal_skill
from tests.apps.harness.support.fakes import FakeProvider, text_step
from tests.apps.harness.support.helpers import (
    acreate_session,
    finish_run,
    make_service,
    parts_for_session,
)

pytestmark = pytest.mark.django_db(transaction=True)


async def _run_two_turns(service, session, org_id, ws_id) -> None:
    """Start two sequential runs (each awaited) to build history."""
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(ws_id)),
    )
    await finish_run(service, session.id)
    await service.start_run(
        session,
        "second",
        StartRunOptions(organization_id=org_id, workspace_id=str(ws_id)),
    )
    await finish_run(service, session.id)


# -- fork title helper -----------------------------------------------------


# -- fork ------------------------------------------------------------------


async def test_fork_copies_parts_and_clears_child_session_id(
    harness_workspace,
) -> None:
    """Forked messages carry parts, but subtask child links are cleared."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)

    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = next(m for m in stored if m.role == "assistant")
    child_id = uuid.uuid4()
    await sync_to_async(HarnessPartRepository.create)(
        message_id=assistant.id,
        type="subtask",
        state="completed",
        title="Explore",
        meta={"subtask_id": "sub-1", "child_session_id": str(child_id)},
    )

    forked = await ConversationService().fork_session(session.id, assistant.id)
    forked_parts = parts_for_session(forked.id)
    assert any(p.type == "text" for p in forked_parts)
    subtask = [p for p in forked_parts if p.type == "subtask"]
    assert len(subtask) == 1
    assert subtask[0].meta.get("subtask_id") == "sub-1"
    assert subtask[0].meta.get("child_session_id") == ""
    # New part rows (no shared IDs with the source session).
    src_parts = parts_for_session(session.id)
    assert {p.id for p in forked_parts}.isdisjoint({p.id for p in src_parts})


async def test_fork_title_increment_and_fresh_usage(harness_workspace) -> None:
    """Fork titles increment; cost/tokens start fresh."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
    await sync_to_async(HarnessSessionRepository.add_usage)(
        session,
        cost=1.25,
        prompt_tokens=10,
        completion_tokens=5,
        total_tokens=15,
    )
    first = await ConversationService().fork_session(session.id)
    first.refresh_from_db()
    assert first.title == "svc (fork #1)"
    assert first.cost == 0.0
    assert dict(first.tokens or {}) == {}

    session.refresh_from_db()
    second = await ConversationService().fork_session(session.id)
    assert second.title == "svc (fork #1)"
    nested = await ConversationService().fork_session(first.id)
    assert nested.title == "svc (fork #2)"


async def test_fork_does_not_copy_todos_and_gates(harness_workspace) -> None:
    """Todos and session gates are scoped per session; forks start empty."""
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await sync_to_async(Todo.objects.create)(
        session=session, content="ship it", status="pending", order=0
    )
    permission = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        tool="bash",
        pattern="reboot",
        title="$ reboot",
    )
    question = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[{"question": "Continue?"}],
    )

    forked = await ConversationService().fork_session(session.id)
    assert TodoRepository.list_for_session(forked.id) == []
    assert len(TodoRepository.list_for_session(session.id)) == 1
    pending = await sync_to_async(PermissionRequestRepository.list_pending_for_session)(
        forked.id
    )
    assert pending == []
    pending_q = await sync_to_async(QuestionRequestRepository.list_pending_for_session)(
        forked.id
    )
    assert pending_q == []
    # Source gates are untouched (fork rejects nothing, deletes nothing).
    assert permission.id is not None
    assert question.id is not None
    assert (
        await sync_to_async(PermissionRequest.objects.get)(id=permission.id)
    ).status == "pending"


async def test_fork_drops_compaction_tail_start_id_outside_prefix(
    harness_workspace,
) -> None:
    """``tail_start_id`` outside the copied prefix is dropped, not dangling."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
    stored = HarnessMessageRepository.list_for_session(session.id)
    assistant = stored[1]
    # Point the checkpoint at a message that will NOT be copied.
    outside = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="user", content="outside"
    )
    await sync_to_async(HarnessPartRepository.create)(
        message_id=assistant.id,
        type="compaction",
        state="completed",
        output="summary",
        meta={"tail_start_id": str(outside.id)},
    )

    forked = await ConversationService().fork_session(session.id, assistant.id)
    checkpoint = next(
        part for part in parts_for_session(forked.id) if part.type == "compaction"
    )
    assert "tail_start_id" not in checkpoint.meta

    full = await ConversationService().fork_session(session.id)
    compactions = [p for p in parts_for_session(full.id) if p.type == "compaction"]
    assert len(compactions) == 1
    # Outside message was copied in the full fork, so the id is remapped.
    assert str(compactions[0].meta.get("tail_start_id", "") or "").strip() != ""
    assert uuid.UUID(str(compactions[0].meta["tail_start_id"])) != outside.id


# -- edit ------------------------------------------------------------------


async def test_edit_truncates_suffix_and_reruns(harness_workspace) -> None:
    """Editing the first prompt drops later turns and starts a new run."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await _run_two_turns(service, session, org_id, harness_workspace.id)

    stored = HarnessMessageRepository.list_for_session(session.id)
    first_user = next(m for m in stored if m.content == "first")
    await service.edit_user_message(
        session.id,
        message_id=first_user.id,
        prompt="first edited",
        options=EditOptions(
            organization_id=org_id, workspace_id=str(harness_workspace.id)
        ),
    )
    await finish_run(service, session.id)

    current = HarnessMessageRepository.list_for_session(session.id)
    assert [m.content for m in current if m.role == "user"] == ["first edited"]
    assert current[-1].role == "assistant"
    assert current[-1].content == "hello"


@pytest.mark.parametrize("commit_succeeds", [False, True])
async def test_edit_cancellation_waits_for_commit_outcome(
    harness_workspace, monkeypatch, commit_succeeds
) -> None:
    """Caller cancellation cannot discard a replacement after its DB commit."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    await _run_two_turns(
        service, session, session.organization_id, harness_workspace.id
    )
    messages_before = HarnessMessageRepository.list_for_session(session.id)
    commit_entered = threading.Event()
    release_commit = threading.Event()
    original_commit = HarnessSessionRepository.commit_message_edit

    def delayed_commit(*args, **kwargs):
        result = original_commit(*args, **kwargs) if commit_succeeds else None
        commit_entered.set()
        if not release_commit.wait(timeout=5):
            raise TimeoutError("Test did not release the edit commit")
        if not commit_succeeds:
            raise ValueError("Edit commit failed")
        return result

    monkeypatch.setattr(HarnessSessionRepository, "commit_message_edit", delayed_commit)
    edit = asyncio.create_task(
        service.edit_user_message(
            session.id,
            message_id=messages_before[0].id,
            prompt="edited",
            options=EditOptions(organization_id=session.organization_id),
        )
    )
    try:
        assert await asyncio.to_thread(commit_entered.wait, 5)
        edit.cancel()
        await asyncio.sleep(0)
        edit.cancel()
        await asyncio.sleep(0)
        assert not edit.done()
    finally:
        release_commit.set()
        with pytest.raises(asyncio.CancelledError):
            await edit
    messages_after = HarnessMessageRepository.list_for_session(session.id)
    if commit_succeeds:
        assert [row.content for row in messages_after if row.role == "user"] == [
            "edited"
        ]
        assert len(messages_after) == 2
        assert messages_after[-1].finish == "error"
    else:
        assert messages_after == messages_before
    session.refresh_from_db()
    assert session.status == "idle"
    assert not service.is_running(session.id)


async def test_edit_rejects_suffix_permission_and_question(harness_workspace) -> None:
    """Pending gates in the dropped suffix end up rejected."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await _run_two_turns(service, session, org_id, harness_workspace.id)

    stored = HarnessMessageRepository.list_for_session(session.id)
    first_user = next(m for m in stored if m.content == "first")
    second_user = next(m for m in stored if m.content == "second")
    keeper = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        tool="bash",
        pattern="keep",
        title="$ keep",
        message_id=first_user.id,
    )
    suffix_perm = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        tool="bash",
        pattern="drop",
        title="$ drop",
        message_id=second_user.id,
    )
    unscoped_perm = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        tool="bash",
        pattern="unscoped",
        title="$ unscoped",
    )
    suffix_question = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[{"question": "Suffix?"}],
        message_id=second_user.id,
    )
    prefix_question = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[{"question": "Prefix?"}],
        message_id=first_user.id,
    )
    unscoped_question = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=org_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[{"question": "Any?"}],
    )

    await service.edit_user_message(
        session.id,
        message_id=second_user.id,
        prompt="second edited",
        options=EditOptions(
            organization_id=org_id, workspace_id=str(harness_workspace.id)
        ),
    )
    await finish_run(service, session.id)

    # The edit target is part of the suffix: both prefix + unscoped gates
    # linked to it (or unscoped) are rejected.
    assert (
        await sync_to_async(PermissionRequest.objects.get)(id=keeper.id)
    ).status == "pending"
    assert (
        await sync_to_async(PermissionRequest.objects.get)(id=suffix_perm.id)
    ).status == "rejected"
    assert (
        await sync_to_async(PermissionRequest.objects.get)(id=unscoped_perm.id)
    ).status == "rejected"
    from apps.harness.models.interactions import QuestionRequest

    assert (
        await sync_to_async(QuestionRequest.objects.get)(id=suffix_question.id)
    ).status == "rejected"
    assert (
        await sync_to_async(QuestionRequest.objects.get)(id=prefix_question.id)
    ).status == "pending"
    assert (
        await sync_to_async(QuestionRequest.objects.get)(id=unscoped_question.id)
    ).status == "rejected"


async def test_edit_aborts_and_deletes_suffix_child_session(
    harness_workspace,
) -> None:
    """Subagent children referenced by the suffix are aborted, no orphans."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
    stored = HarnessMessageRepository.list_for_session(session.id)
    first_user = next(m for m in stored if m.role == "user")
    assistant = next(m for m in stored if m.role == "assistant")

    child = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="child",
        agent_name="explore",
        mode="build",
        model="fake-model",
        parent_id=session.id,
    )
    await sync_to_async(HarnessPartRepository.create)(
        message_id=assistant.id,
        type="subtask",
        state="completed",
        title="Explore",
        meta={"subtask_id": "sub-1", "child_session_id": str(child.id)},
    )
    assert await sync_to_async(HarnessSessionRepository.get_by_id)(child.id) is not None

    await service.edit_user_message(
        session.id,
        message_id=first_user.id,
        prompt="first edited",
        options=EditOptions(
            organization_id=org_id, workspace_id=str(harness_workspace.id)
        ),
    )
    await finish_run(service, session.id)

    assert await sync_to_async(HarnessSessionRepository.get_by_id)(child.id) is None
    remaining = parts_for_session(session.id)
    assert all(
        str((p.meta or {}).get("child_session_id", "") or "") != str(child.id)
        for p in remaining
    )


async def test_edit_keeps_prefix_child_session(harness_workspace) -> None:
    """Children referenced only before the edit target survive the edit."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await _run_two_turns(service, session, org_id, harness_workspace.id)
    stored = HarnessMessageRepository.list_for_session(session.id)
    first_assistant = next(m for m in stored if m.role == "assistant")
    second_user = next(m for m in stored if m.content == "second")

    child = await sync_to_async(HarnessSessionRepository.create)(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="child",
        agent_name="explore",
        mode="build",
        model="fake-model",
        parent_id=session.id,
    )
    await sync_to_async(HarnessPartRepository.create)(
        message_id=first_assistant.id,
        type="subtask",
        state="completed",
        title="Explore",
        meta={"subtask_id": "sub-1", "child_session_id": str(child.id)},
    )
    await service.edit_user_message(
        session.id,
        message_id=second_user.id,
        prompt="second edited",
        options=EditOptions(
            organization_id=org_id, workspace_id=str(harness_workspace.id)
        ),
    )
    await finish_run(service, session.id)
    assert await sync_to_async(HarnessSessionRepository.get_by_id)(child.id) is not None


async def test_edit_restores_original_title(harness_workspace) -> None:
    """The rerun must not regenerate the title of an existing session."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await service.start_run(
        session,
        "first",
        StartRunOptions(organization_id=org_id, workspace_id=str(harness_workspace.id)),
    )
    await finish_run(service, session.id)
    session.refresh_from_db()
    renamed = await sync_to_async(HarnessSessionRepository.set_title)(
        session, "My custom title"
    )
    user_msg = next(
        m
        for m in HarnessMessageRepository.list_for_session(renamed.id)
        if m.role == "user"
    )
    await service.edit_user_message(
        renamed.id,
        message_id=user_msg.id,
        prompt="first edited",
        options=EditOptions(
            organization_id=org_id, workspace_id=str(harness_workspace.id)
        ),
    )
    await finish_run(service, renamed.id)
    renamed.refresh_from_db()
    assert renamed.title == "My custom title"


async def test_edit_empty_overrides_are_noop(harness_workspace) -> None:
    """Empty mode/model/effort strings leave the session config untouched."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await sync_to_async(HarnessSessionRepository.set_model)(session, "keep-model")
    session = await sync_to_async(HarnessSessionRepository.set_reasoning_effort)(
        session, "high"
    )
    session.refresh_from_db()
    user_msg = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="user", content="first"
    )
    await service.edit_user_message(
        session.id,
        message_id=user_msg.id,
        prompt="first edited",
        options=EditOptions(
            mode="",
            model="   ",
            reasoning_effort="",
            organization_id=org_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await finish_run(service, session.id)
    session.refresh_from_db()
    assert session.mode == "build"
    assert session.agent_name == "build"
    assert session.model == "keep-model"
    assert session.reasoning_effort == "high"


async def test_edit_preserves_auto_model_and_effort(
    harness_workspace, provider_account_factory, monkeypatch
) -> None:
    """Resolved per-turn defaults must not become persistent edit overrides."""
    from unittest.mock import AsyncMock

    from apps.harness.agent_settings.service import AgentConfigService

    # This settings regression owns no Socket.IO lifecycle or network transport.
    service = HarnessService(emit=AsyncMock())
    session = await acreate_session(harness_workspace, title="svc")
    HarnessSessionRepository.set_model(session, "")
    AgentConfigService().save_configs(
        session.organization_id,
        [{"agent": "build", "model": "openrouter/openai/gpt-4.1", "effort": "high"}],
    )
    provider_account_factory("openrouter")
    user_message = HarnessMessageRepository.create(
        session_id=session.id, role="user", content="original"
    )

    async def complete_without_network(*, session, assistant, **kwargs) -> None:
        await sync_to_async(HarnessMessageRepository.complete)(assistant, finish="stop")
        await sync_to_async(HarnessSessionRepository.mark_status)(session, "idle")

    monkeypatch.setattr(service, "execute_run", complete_without_network)
    assistant = await service.edit_user_message(
        session.id,
        message_id=user_message.id,
        prompt="edited",
        options=EditOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    # The stubbed run may settle before edit_user_message returns.
    if (task := service.run_registry.get_task(str(session.id))) is not None:
        await task
    session.refresh_from_db()
    assert session.model == ""
    assert session.reasoning_effort == ""
    assert assistant.model == "openrouter/openai/gpt-4.1"
    assert assistant.reasoning_effort == "high"


async def test_edit_applies_mode_model_effort(harness_workspace) -> None:
    """Explicit overrides are persisted before the rerun starts."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    user_msg = await sync_to_async(HarnessMessageRepository.create)(
        session_id=session.id, role="user", content="first"
    )
    await service.edit_user_message(
        session.id,
        message_id=user_msg.id,
        prompt="first edited",
        options=EditOptions(
            mode="plan",
            model="new-model",
            reasoning_effort="low",
            organization_id=org_id,
            workspace_id=str(harness_workspace.id),
        ),
    )
    await finish_run(service, session.id)
    session.refresh_from_db()
    assert session.mode == "plan"
    assert session.agent_name == "plan"
    assert session.model == "new-model"
    assert session.reasoning_effort == "low"
    assistant = HarnessMessageRepository.list_for_session(session.id)[-1]
    assert assistant.model == "new-model"
    assert assistant.reasoning_effort == "low"


async def test_an_edit_keeps_or_replaces_the_skills_of_its_message(
    harness_workspace,
) -> None:
    """Without a new choice the message keeps those that are still usable."""
    service, _, _ = make_service()
    session = await acreate_session(harness_workspace, title="svc")
    owner = harness_workspace.created_by_id
    first, second, gone = [
        await sync_to_async(personal_skill)(harness_workspace, name, f"{name} body.")
        for name in ("First", "Second", "Gone")
    ]
    await service.start_run(
        session,
        "original",
        StartRunOptions(user_id=owner, skill_ids=[str(first.id), str(gone.id)]),
    )
    await finish_run(service, session.id)
    await sync_to_async(PluginSkill.objects.filter(id=gone.id).delete)()

    async def edited(skill_ids: list[str] | None) -> HarnessMessage:
        user = HarnessMessageRepository.list_for_session(session.id)[0]
        await service.edit_user_message(
            session.id,
            message_id=user.id,
            prompt="edited",
            options=EditOptions(user_id=owner, skill_ids=skill_ids),
        )
        await finish_run(service, session.id)
        return HarnessMessageRepository.list_for_session(session.id)[0]

    kept = await edited(None)
    assert kept.skill_ids == [str(first.id)]
    assert "First body." in kept.skill_context
    assert "Gone body." not in kept.skill_context
    replaced = await edited([str(second.id)])
    assert replaced.skill_ids == [str(second.id)]
    assert "First body." not in replaced.skill_context
    assert "Second body." in replaced.skill_context


async def test_edit_history_contains_edited_prompt(harness_workspace) -> None:
    """The rerun history is built from the truncated prefix + edit prompt."""
    seen: list[list[str]] = []

    class RecordingProvider(FakeProvider):
        async def chat_stream(self, model, messages, tools, opts=None):
            seen.append([str(m.content) for m in messages])
            yield Delta(text="ok", usage=Usage(1, 1, 2))

    recording = RecordingProvider([text_step("ok")])
    service, _, _ = make_service(provider=recording)
    session = await acreate_session(harness_workspace, title="svc")
    org_id = harness_workspace.organization_id
    await _run_two_turns(service, session, org_id, harness_workspace.id)
    # Two runs recorded; the edit rerun is the third provider call.
    stored = HarnessMessageRepository.list_for_session(session.id)
    first_user = next(m for m in stored if m.content == "first")
    await service.edit_user_message(
        session.id,
        message_id=first_user.id,
        prompt="first edited",
        options=EditOptions(
            organization_id=org_id, workspace_id=str(harness_workspace.id)
        ),
    )
    await finish_run(service, session.id)
    assert len(seen) == 3
    assert "second" not in " ".join(seen[2])
    assert "first edited" in " ".join(seen[2])


async def test_fork_preserves_session_config(harness_workspace) -> None:
    """Forks inherit mode/agent/model/effort of the source."""
    session = await acreate_session(harness_workspace, title="svc")
    await sync_to_async(HarnessSessionRepository.set_mode)(session, "plan")
    await sync_to_async(HarnessSessionRepository.set_model)(session, "m-1")
    await sync_to_async(HarnessSessionRepository.set_reasoning_effort)(session, "high")
    session.refresh_from_db()

    forked = await ConversationService().fork_session(session.id)
    assert forked.mode == "plan"
    assert forked.agent_name == "plan"
    assert forked.model == "m-1"
    assert forked.reasoning_effort == "high"
