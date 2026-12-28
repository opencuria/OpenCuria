"""Chat tools: listing, transcripts, answering, sending and starting."""

from __future__ import annotations

import uuid

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.services import HarnessService
from apps.mcp_app.tools import chat_transcripts, chats
from apps.organizations.models import Membership, MembershipRole
from apps.runners.models.workspaces import Workspace
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.accounts.factories import create_user
from tests.apps.mcp_app.conftest import fails, ok
from tests.apps.runners.factories import create_member

pytestmark = pytest.mark.django_db(transaction=True)


def _chat(world, *, title="Fix login bug", status="idle", turns=1):
    """Persist a chat with *turns* user/assistant exchanges and tool steps."""
    session = HarnessSession.objects.create(
        workspace=world.workspace,
        organization_id=world.org.id,
        title=title,
        status=status,
        created_by=world.user,
        last_message_at=timezone.now(),
    )
    position = 0
    for turn in range(turns):
        HarnessMessage.objects.create(
            session=session,
            role="user",
            content=f"question {turn}",
            position=position,
        )
        reply = HarnessMessage.objects.create(
            session=session,
            role="assistant",
            finish="stop",
            position=position + 1,
            completed_at=timezone.now(),
        )
        HarnessPart.objects.create(
            message=reply,
            type="tool",
            state="completed",
            title="Run tests",
            output="42 passed",
            display={"tool": "bash", "summary": "Run tests"},
            position=0,
        )
        HarnessPart.objects.create(
            message=reply,
            type="text",
            state="completed",
            output=f"answer {turn}",
            position=1,
        )
        position += 2
    return session


async def test_chat_list_filters_by_workspace_and_state(world):
    idle = await sync_to_async(_chat)(world, title="Idle chat")
    await sync_to_async(_chat)(world, title="Busy chat", status="busy")

    everything = await ok(world.ctx(), "chat_list")
    running = await ok(
        world.ctx(), "chat_list", workspace="billing-api", state="running"
    )

    assert {c["title"] for c in everything["chats"]} == {"Idle chat", "Busy chat"}
    assert [c["title"] for c in running["chats"]] == ["Busy chat"]
    assert running["chats"][0]["workspace"] == "billing-api"
    found = await ok(world.ctx(), "chat_list", query="idle")
    assert found["chats"][0]["chat_id"] == str(idle.id)


async def test_chat_read_renders_turns_steps_and_paging(world):
    session = await sync_to_async(_chat)(world, turns=3)
    ctx = world.ctx()

    page = await ok(ctx, "chat_read", chat_id=str(session.id), limit=2)

    assert page["state"] == "idle"
    assert page["chat"]["workspace"]["name"] == "billing-api"
    assert page["total_messages"] == 6
    assert [m["index"] for m in page["messages"]] == [4, 5]
    assert page["messages"][1] == {
        "index": 5,
        "role": "assistant",
        "text": "answer 2",
        "activity": ["bash: Run tests"],
        "created_at": page["messages"][1]["created_at"],
    }
    assert page["next_before"] == 4

    older = await ok(ctx, "chat_read", chat_id=str(session.id), limit=2, before=4)
    assert [m["text"] for m in older["messages"]] == ["question 1", "answer 1"]

    full = await ok(ctx, "chat_read", chat_id=str(session.id), limit=1, detail="full")
    step = full["messages"][0]["activity"][0]
    detail = await ok(
        ctx, "chat_read", chat_id=str(session.id), part_id=step["part_id"]
    )
    assert detail["part"]["output"] == "42 passed"
    assert detail["part"]["tool"] == "bash"


async def test_pending_question_is_answered_with_chat_respond(world):
    session = await sync_to_async(_chat)(world, status="busy")
    request = await sync_to_async(QuestionRequest.objects.create)(
        organization_id=world.org.id,
        workspace_id=world.workspace.id,
        session_id=session.id,
        questions=[
            {
                "header": "DB",
                "question": "Which database?",
                "options": [{"label": "Postgres"}, {"label": "SQLite"}],
            }
        ],
        status="pending",
    )
    ctx = world.ctx()

    page = await ok(ctx, "chat_read", chat_id=str(session.id))
    listed = await ok(ctx, "chat_list", state="waiting_for_input")

    assert page["state"] == "waiting_for_input"
    pending = page["waiting_for_input"][0]
    assert pending["request_id"] == str(request.id)
    assert pending["questions"][0]["options"] == ["Postgres", "SQLite"]
    assert listed["chats"][0]["chat_id"] == str(session.id)

    wrong_kind = await fails(
        ctx,
        "chat_respond",
        chat_id=str(session.id),
        request_id=str(request.id),
    )
    assert "pass answers" in wrong_kind

    answered = await ok(
        ctx,
        "chat_respond",
        chat_id=str(session.id),
        request_id=str(request.id),
        answers=["Postgres"],
    )
    assert answered["resolved"] == {"type": "question", "status": "answered"}
    await sync_to_async(request.refresh_from_db)()
    assert request.answers == ["Postgres"]

    stale = await fails(
        ctx,
        "chat_respond",
        chat_id=str(session.id),
        request_id=str(request.id),
        answers=["Postgres"],
    )
    assert "No pending request" in stale


async def test_chat_respond_leaves_another_members_run_alone(world):
    """The answer would steer a run that has that member's rights."""

    def ask() -> tuple[HarnessSession, QuestionRequest]:
        session = _chat(world)
        message = HarnessMessage.objects.create(
            session=session, role="assistant", position=2
        )
        HarnessRunRepository.create_attempt(
            session_id=session.id,
            assistant_message_id=message.id,
            user_id=create_user(f"asker-{uuid.uuid4()}@example.com").id,
        )
        return session, QuestionRequest.objects.create(
            organization_id=world.org.id,
            workspace_id=world.workspace.id,
            session_id=session.id,
            message_id=message.id,
            questions=[{"question": "Which database?"}],
        )

    session, request = await sync_to_async(ask)()
    refused = await fails(
        world.ctx(),
        "chat_respond",
        chat_id=str(session.id),
        request_id=str(request.id),
        answers=["Postgres"],
    )
    assert "started this run" in refused
    await sync_to_async(request.refresh_from_db)()
    assert request.status == "pending"


async def test_chat_read_keeps_mixed_child_gates_ordered_and_scoped(world):
    """Combined reads keep MCP's permission-first contract and child identity."""
    root = await sync_to_async(_chat)(world, status="busy")
    sibling = await sync_to_async(_chat)(world, status="busy")
    child = await sync_to_async(HarnessSession.objects.create)(
        workspace=world.workspace,
        organization_id=world.org.id,
        parent=root,
        agent_name="explore",
    )
    permission = await sync_to_async(PermissionRequestRepository.create)(
        organization_id=world.org.id,
        workspace_id=world.workspace.id,
        session_id=child.id,
        tool="bash",
        pattern="pwd",
    )
    questions = [
        await sync_to_async(QuestionRequest.objects.create)(
            organization_id=world.org.id,
            workspace_id=world.workspace.id,
            session_id=session.id,
            questions=[{"question": "Continue?"}],
        )
        for session in [child, sibling]
    ]

    page = await ok(world.ctx(), "chat_read", chat_id=str(root.id))
    gates = page["waiting_for_input"]
    assert [row["type"] for row in gates] == ["permission", "question"]
    assert [row["request_id"] for row in gates] == [
        str(permission.id),
        str(questions[0].id),
    ]
    assert all(row["agent"] == "explore" for row in gates)
    assert all(row["subagent_chat_id"] == str(child.id) for row in gates)


async def test_chat_send_steers_a_running_agent(world, monkeypatch):
    session = await sync_to_async(_chat)(world, status="busy")
    steered = []

    async def steer_run(self, target, prompt, *, user_id=None, skill_ids=None):
        steered.append((target.id, prompt, user_id, skill_ids))

    monkeypatch.setattr(HarnessService, "is_running", lambda self, sid: True)
    monkeypatch.setattr(HarnessService, "steer_run", steer_run)
    ctx = world.ctx()

    plugin = await ok(
        ctx,
        "plugin_create",
        name="House rules",
        skills=[{"name": "Conventions", "body": "Be terse."}],
        enable=False,
    )
    result = await ok(
        ctx,
        "chat_send",
        chat_id=str(session.id),
        prompt="Use Postgres",
        skills=["Conventions"],
    )
    blocked = await fails(
        ctx, "chat_send", chat_id=str(session.id), prompt="x", model="other"
    )

    assert result["delivery"] == "delivered_into_running_turn"
    skill_id = plugin["skills"][0]["skill_id"]
    assert steered == [(session.id, "Use Postgres", world.user.id, [skill_id])]
    assert "chat_stop" in blocked


async def test_chat_send_starts_a_turn_and_returns_the_reply(world, monkeypatch):
    session = await sync_to_async(_chat)(world)
    started = []

    async def start_run(self, target, prompt, options):
        started.append((target.mode, prompt, options.user_id))

        def reply():
            HarnessMessage.objects.create(
                session=target, role="user", content=prompt, position=2
            )
            message = HarnessMessage.objects.create(
                session=target, role="assistant", finish="stop", position=3
            )
            HarnessPart.objects.create(
                message=message, type="text", output="Done.", position=0
            )

        await sync_to_async(reply)()

    monkeypatch.setattr(HarnessService, "start_run", start_run)

    result = await ok(
        world.ctx(),
        "chat_send",
        chat_id=str(session.id),
        prompt="Ship it",
        mode="plan",
        wait_seconds=5,
    )

    assert started == [("plan", "Ship it", world.user.id)]
    assert result["delivery"] == "new_turn"
    assert result["state"] == "idle"
    assert [m["text"] for m in result["reply"]] == ["Done."]


async def test_chats_need_a_running_workspace(world):
    world.workspace.status = WorkspaceStatus.STOPPED
    await sync_to_async(world.workspace.save)()

    error = await fails(world.ctx(), "chat_start", workspace="billing-api", prompt="Hi")

    assert "workspace_start" in error
    assert await sync_to_async(HarnessSession.objects.count)() == 0


async def test_chat_start_creates_a_chat_with_skills(world, monkeypatch):
    runs = []

    async def start_run(self, target, prompt, options):
        runs.append((prompt, options.skill_ids))

    monkeypatch.setattr(HarnessService, "start_run", start_run)
    ctx = world.ctx()
    plugin = await ok(
        ctx,
        "plugin_create",
        name="Team rules",
        skills=[{"name": "Conventions", "body": "Be terse."}],
        enable=False,
    )
    skill_id = plugin["skills"][0]["skill_id"]

    result = await ok(
        ctx,
        "chat_start",
        workspace="billing-api",
        prompt="Add a health check",
        title="Health check",
        skills=["Conventions"],
    )

    assert result["chat"]["title"] == "Health check"
    assert result["chat"]["engine"] == "native"
    assert runs == [("Add a health check", [skill_id])]


async def test_codex_effort_is_discoverable_and_applied_to_start_and_followups(
    world, codex_account, monkeypatch
):
    runs = []

    async def start_run(self, target, prompt, options):
        runs.append((target.model, target.reasoning_effort))

    monkeypatch.setattr(HarnessService, "start_run", start_run)
    ctx = world.ctx()
    models = await ok(ctx, "model_list", engine="codex")
    model = next(m for m in models["models"] if m["model"] == "chatgpt/gpt-6.3-astra")
    assert "ultra" in model["reasoning_efforts"]
    assert model["default_effort"] == "high"
    created = await ok(
        ctx,
        "chat_start",
        workspace="billing-api",
        prompt="Review",
        engine="codex",
        reasoning_effort="ultra",
    )
    chat_id = created["chat"]["chat_id"]
    assert created["chat"]["reasoning_effort"] == "ultra"
    for settings in ({}, {"reasoning_effort": "medium"}, {"reasoning_effort": ""}):
        await ok(ctx, "chat_send", chat_id=chat_id, prompt="Continue", **settings)
    assert runs == [
        (model["model"], "ultra"),
        (model["model"], "ultra"),
        (model["model"], "medium"),
        (model["model"], "high"),
    ]
    session = await sync_to_async(HarnessSession.objects.get)(id=chat_id)
    assert session.reasoning_effort == "high"

    invalid = await fails(
        ctx, "chat_send", chat_id=chat_id, prompt="Continue", reasoning_effort="turbo"
    )
    assert "Invalid Codex reasoning effort" in invalid
    await sync_to_async(ProviderAccountService().select_account)(
        world.org.id, world.user.id, "chatgpt", None
    )
    denied = await fails(
        ctx,
        "chat_send",
        chat_id=chat_id,
        prompt="Continue",
        reasoning_effort="low",
    )
    assert "No chatgpt account selected for Codex" in denied
    await sync_to_async(session.refresh_from_db)()
    assert session.reasoning_effort == "high"
    assert len(runs) == 4


async def test_chats_of_other_users_are_not_found(world):
    session = await sync_to_async(_chat)(world)

    def make_stranger():
        stranger = create_user(f"s-{uuid.uuid4().hex[:8]}@x.com")
        Membership.objects.create(
            user=stranger, organization=world.org, role=MembershipRole.MEMBER
        )
        return stranger

    stranger = await sync_to_async(make_stranger)()
    ctx = world.ctx(user=stranger)

    assert "not found" in await fails(ctx, "chat_read", chat_id=str(session.id))
    assert "not found" in await fails(ctx, "chat_delete", chat_id=str(session.id))
    assert "is not a chat ID" in await fails(ctx, "chat_read", chat_id="Fix login bug")


@pytest.mark.parametrize("engine", ["claude", "codex"])
@pytest.mark.parametrize("missing_owner", [False, True])
@pytest.mark.parametrize("tool", ["chat_send", "chat_respond"])
async def test_external_chat_actions_preserve_owner_denial_contract(
    world, engine: str, missing_owner: bool, tool: str
) -> None:
    """An owned workspace can contain a chat owned by another personal account."""

    def create() -> HarnessSession:
        owner = (
            None
            if missing_owner
            else create_user(f"other-chat-owner-{uuid.uuid4()}@example.com")
        )
        return HarnessSession.objects.create(
            workspace=world.workspace,
            organization_id=world.org.id,
            harness_id=engine,
            created_by=owner,
        )

    session = await sync_to_async(create)()
    arguments = (
        {"prompt": "hello"}
        if tool == "chat_send"
        else {"request_id": str(uuid.uuid4()), "answers": ["yes"]}
    )
    error = await fails(world.ctx(), tool, chat_id=str(session.id), **arguments)

    assert error == (
        "Error: Only the user who started this chat can use its external engine "
        "connection."
    )
    assert not await sync_to_async(
        HarnessMessage.objects.filter(session=session).exists
    )()


async def test_chat_send_to_subagent_preserves_parent_hint(world) -> None:
    """The MCP error points the caller at the parent without starting a turn."""
    parent = await sync_to_async(_chat)(world)
    child = await sync_to_async(HarnessSession.objects.create)(
        workspace=world.workspace,
        organization_id=world.org.id,
        created_by=world.user,
        parent=parent,
    )

    error = await fails(world.ctx(), "chat_send", chat_id=str(child.id), prompt="hi")

    assert error == (
        "Error: This is a subagent chat started by another agent; send messages to "
        f"its parent chat {parent.id} instead."
    )
    assert not await sync_to_async(
        HarnessMessage.objects.filter(session=child).exists
    )()


async def test_saved_part_detail_does_not_resolve_live_harness(
    world, monkeypatch
) -> None:
    """MCP expands saved details without execution and still scopes parts to chats."""
    session = await sync_to_async(_chat)(world)
    other = await sync_to_async(_chat)(world)
    part = await sync_to_async(HarnessPart.objects.get)(
        message__session=session, type="tool"
    )

    def unexpected_execution() -> None:
        pytest.fail("Saved part detail must not resolve live run orchestration")

    for module in (chats, chat_transcripts):
        monkeypatch.setattr(module, "get_harness_service", unexpected_execution)
    detail = await ok(
        world.ctx(), "chat_read", chat_id=str(session.id), part_id=str(part.id)
    )
    assert detail["part"]["part_id"] == str(part.id)
    assert detail["part"]["output"] == "42 passed"
    error = await fails(
        world.ctx(), "chat_read", chat_id=str(other.id), part_id=str(part.id)
    )
    assert f"Step {part.id} does not belong to chat {other.id}" in error


async def _share(world, sharing: WorkspaceSharing) -> None:
    await sync_to_async(Workspace.objects.filter(id=world.workspace.id).update)(
        sharing=sharing
    )


def _member_chat(world, member, title: str) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=world.workspace,
        organization_id=world.org.id,
        title=title,
        created_by=member,
        last_message_at=timezone.now(),
    )


async def test_members_list_and_read_chats_only_where_shared_for_use(world):
    owners = await sync_to_async(_chat)(world, title="Owner chat")
    member = world.ctx(user=await sync_to_async(create_member)(world.org))

    await _share(world, WorkspaceSharing.PREVIEWS)
    assert (await ok(member, "chat_list"))["chats"] == []
    assert "this needs use" in await fails(member, "chat_list", workspace="billing-api")
    assert "not found" in await fails(member, "chat_read", chat_id=str(owners.id))

    await _share(world, WorkspaceSharing.USE)
    listed = await ok(member, "chat_list", workspace="billing-api")
    read = await ok(member, "chat_read", chat_id=str(owners.id))
    assert [chat["title"] for chat in listed["chats"]] == ["Owner chat"]
    assert read["chat"]["workspace"]["name"] == "billing-api"
    assert read["total_messages"] == 2


async def test_chat_delete_needs_the_starter_or_a_manager(world):
    owners = await sync_to_async(_chat)(world, title="Owner chat")
    user = await sync_to_async(create_member)(world.org)
    theirs = await sync_to_async(_member_chat)(world, user, "Member chat")
    member = world.ctx(user=user)
    await _share(world, WorkspaceSharing.USE)

    refused = await fails(member, "chat_delete", chat_id=str(owners.id))
    deleted = await ok(member, "chat_delete", chat_id=str(theirs.id))

    assert refused == (
        "Error: Only whoever started this chat, or a member who manages its "
        "workspace, can delete it."
    )
    assert deleted["deleted"] is True
    assert await sync_to_async(HarnessSession.objects.filter(id=owners.id).exists)()

    await _share(world, WorkspaceSharing.MANAGE)
    assert (await ok(member, "chat_delete", chat_id=str(owners.id)))["deleted"]
    again = await sync_to_async(_member_chat)(world, user, "Member chat again")
    assert (await ok(world.ctx(), "chat_delete", chat_id=str(again.id)))["deleted"]
    assert not await sync_to_async(
        HarnessSession.objects.filter(workspace=world.workspace).exists
    )()
