"""Integration tests for HarnessService's Claude engine orchestration seam."""

from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest

from apps.harness.contracts.runs import EditOptions, StartRunOptions
from apps.harness.engines.claude.errors import ClaudeTranscriptError
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessPart,
    HarnessSession,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.models import PermissionAllowlist, PermissionRequest
from apps.harness.permissions.service import PermissionService
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.runs.timeline import FRONTEND_EVENT_PART
from apps.harness.sessions.conversations import ConversationService
from common.exceptions import AuthenticationError, ConflictError
from tests.apps.harness.engines.claude.service_fixtures import (
    FakeClaudeEngine,
    claude_service,
    finished_run,
    new_claude_session,
    personal_skill,
    run_task,
)
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.runners.factories import create_workspace

pytestmark = pytest.mark.django_db(transaction=True)


async def test_closing_run_blocks_mutations_until_runner_release(harness_workspace):
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior="cleanup_pending"
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session,
        "leave recovery required",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)
    attempt = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assert attempt.status == "closing"

    service.accessor_factory = None
    messages_before = HarnessMessageRepository.list_for_session(session.id)
    user_message = messages_before[0]
    with pytest.raises(ConflictError):
        await service.edit_user_message(
            session.id,
            message_id=user_message.id,
            prompt="must not destructively edit",
            options=EditOptions(
                organization_id=session.organization_id,
                user_id=harness_workspace.created_by_id,
            ),
        )
    with pytest.raises(ConflictError):
        await service.delete_session(session.id)
    with pytest.raises(ConflictError):
        await service.abort_run(session.id)
    assert HarnessRunRepository.get_open_for_session(session.id) is not None
    assert HarnessMessageRepository.list_for_session(session.id) == messages_before
    assert HarnessSession.objects.filter(id=session.id).exists()

    # Recovery must positively confirm runner release before delete can cascade.
    recovery_accessor = FakeAccessor(
        str(session.workspace_id),
        desktop_result={"ok": True, "lease_state": "released"},
    )
    service.accessor_factory = lambda _workspace_id: recovery_accessor
    await service.delete_session(session.id)
    assert any(
        action == "release"
        for action, _args, _timeout in recovery_accessor.desktop_calls
    )
    assert not HarnessSession.objects.filter(id=session.id).exists()
    assert not HarnessRunRepository.model.objects.filter(id=attempt.id).exists()


async def test_claude_run_uses_persisted_always_allowlist(harness_workspace):
    """Claude's shared ask callback skips an already allowlisted action."""
    permissions = PermissionService(
        evaluator=PermissionEvaluator(global_rules={"*": "ask"})
    )
    connection_id = uuid.uuid4()
    service, _registry, _connections, _events = claude_service(
        connection_id=connection_id,
        behavior="ask_permission",
        permissions=permissions,
    )
    session = await new_claude_session(service, harness_workspace)
    await service.start_run(
        session,
        "approve this action always",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    request = None
    for _ in range(50):
        request = await asyncio.to_thread(
            lambda: PermissionRequest.objects.filter(session_id=session.id).first()
        )
        if request is not None:
            break
        await asyncio.sleep(0.01)
    assert request is not None
    await service.interactions.resolve_permission(
        session=session, request_id=request.id, response="always"
    )
    first_task = service.run_registry.get_task(str(session.id))
    if first_task is not None:
        await first_task

    assistant = await service.start_run(
        session,
        "reuse the persisted grant",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)

    assert assistant.finish == "stop"
    assert PermissionAllowlist.objects.filter(
        organization_id=session.organization_id,
        workspace_id=session.workspace_id,
        tool="edit",
        pattern="/workspace/src/file.py",
    ).exists()
    assert PermissionRequest.objects.filter(session_id=session.id).count() == 1


async def test_claude_run_still_requests_nonmatching_allowlist_action(
    harness_workspace,
):
    """A persisted grant for one path does not authorize another path."""
    permissions = PermissionService(
        evaluator=PermissionEvaluator(global_rules={"*": "ask"})
    )
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(),
        behavior="ask_permission_other",
        permissions=permissions,
    )
    session = await new_claude_session(service, harness_workspace)
    PermissionAllowlist.objects.create(
        organization_id=session.organization_id,
        workspace_id=session.workspace_id,
        tool="edit",
        pattern="/workspace/src/file.py",
    )

    await service.start_run(
        session,
        "ask for a different path",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    request = None
    for _ in range(50):
        request = await asyncio.to_thread(
            lambda: PermissionRequest.objects.filter(session_id=session.id).first()
        )
        if request is not None:
            break
        await asyncio.sleep(0.01)
    assert request is not None, "effective Claude ask did not create a request"
    assert request.status == "pending"
    assert request.pattern == "/workspace/src/other.py"

    await service.interactions.resolve_permission(
        session=session, request_id=request.id, response="once"
    )
    await finished_run(service, session)
    assert PermissionRequest.objects.filter(session_id=session.id).count() == 1


async def test_claude_edit_preflights_inherited_skill_before_deleting_suffix(
    harness_workspace,
):
    """An invalid inherited selection preserves Claude history and transcript ID."""
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4()
    )
    session = await new_claude_session(service, harness_workspace)
    for prompt in ("first turn", "second turn"):
        await service.start_run(
            session,
            prompt,
            StartRunOptions(
                organization_id=session.organization_id,
                user_id=harness_workspace.created_by_id,
            ),
        )
        await finished_run(service, session)

    messages_before = HarnessMessageRepository.list_for_session(session.id)
    transcript_id_before = session.external_session_id
    assert transcript_id_before
    skill = personal_skill(
        harness_workspace, "Oversized inherited skill", "x" * (64 * 1024 + 1)
    )
    session.skill_ids = [str(skill.id)]
    session.save(update_fields=["skill_ids"])
    target = next(message for message in messages_before if message.role == "user")

    with pytest.raises(ValueError, match="skill body exceeds the managed size limit"):
        await service.edit_user_message(
            session.id,
            message_id=target.id,
            prompt="must not delete history",
            options=EditOptions(
                organization_id=session.organization_id,
                user_id=harness_workspace.created_by_id,
            ),
        )

    assert HarnessMessageRepository.list_for_session(session.id) == messages_before
    session.refresh_from_db()
    assert session.external_session_id == transcript_id_before


async def test_claude_run_persists_engine_binding_and_secret_free_result(
    harness_workspace,
):
    connection_id = uuid.uuid4()
    service, registry, connections, events = claude_service(connection_id=connection_id)
    session = await new_claude_session(service, harness_workspace)

    assert session.harness_id == "claude"
    assert session.created_by_id == harness_workspace.created_by_id
    assert session.model == "sonnet"
    assert session.reasoning_effort == "high"
    assert connections.resolutions == []

    assistant = await service.start_run(
        session,
        "Summarize the repository",
        StartRunOptions(
            organization_id=session.organization_id,
            workspace_id=str(session.workspace_id),
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)

    await asyncio.to_thread(assistant.refresh_from_db)
    await asyncio.to_thread(session.refresh_from_db)
    assert assistant.content == "Claude: done"
    assert assistant.harness_id == "claude"
    assert assistant.engine_meta["harness_id"] == "claude"
    assert "do-not-persist-this-token" not in str(assistant.engine_meta)
    assert session.external_session_id == assistant.engine_meta["external_session_id"]
    assert session.status == "idle"
    attempt = HarnessRunRepository.get_open_for_session(session.id)
    assert attempt is None
    assert registry.created[0][0] == "claude"
    assert registry.created[0][1]["auth_env"] == {
        "ANTHROPIC_API_KEY": "do-not-persist-this-token"
    }
    assert any(name == FRONTEND_EVENT_PART for name, _ in events)
    assert all("do-not-persist-this-token" not in str(data) for _, data in events)


async def test_claude_fork_and_edit_never_resume_stale_cli_suffix(
    harness_workspace,
):
    service, registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4()
    )
    session = await new_claude_session(service, harness_workspace)
    first_assistant = await service.start_run(
        session,
        "first prompt",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)
    first_assistant.refresh_from_db()
    user_message = HarnessMessageRepository.list_for_session(session.id)[0]
    original_external_id = session.external_session_id
    assert original_external_id

    forked = await ConversationService().fork_session(session.id)
    forked.refresh_from_db()
    assert forked.harness_id == "claude"
    assert forked.created_by_id == session.created_by_id
    assert forked.external_session_id == ""
    assert forked.engine_state == {}
    copied = HarnessMessageRepository.list_for_session(forked.id)
    assert copied[-1].engine_meta == first_assistant.engine_meta
    assert copied[-1].harness_id == "claude"

    await service.edit_user_message(
        session.id,
        message_id=user_message.id,
        prompt="edited prompt",
        options=EditOptions(
            organization_id=session.organization_id,
            workspace_id=str(session.workspace_id),
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)
    session.refresh_from_db()
    assert session.external_session_id != original_external_id
    assert registry.created[-1][1]["external_session_id"] == ""
    assert (
        HarnessMessageRepository.list_for_session(session.id)[0].content
        == "edited prompt"
    )


async def test_claude_closing_callbacks_still_finalize_success_and_error(
    harness_workspace,
):
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior="closing_result"
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session,
        "closing result",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)
    assistant.refresh_from_db()
    session.refresh_from_db()
    row = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assert row.status == "completed"
    assert assistant.finish == "stop"
    assert assistant.content == "Claude: done"
    assert session.status == "idle"

    from apps.runners.enums import RunnerStatus
    from apps.runners.models.runners import Runner
    from common.utils import hash_token
    from common.workspace_lifecycle import WorkspaceStatus
    from tests.apps.accounts.factories import create_user

    user = create_user(
        email=f"closing-{uuid.uuid4().hex[:8]}@example.com", password="secret"
    )
    runner = Runner.objects.create(
        name="closing-runner",
        api_token_hash=hash_token(uuid.uuid4().hex),
        status=RunnerStatus.ONLINE,
        sid=f"closing-{uuid.uuid4().hex[:8]}",
        organization_id=harness_workspace.runner.organization_id,
    )
    second_workspace = create_workspace(
        runner=runner,
        name="Closing Workspace",
        status=WorkspaceStatus.RUNNING,
        created_by=user,
    )
    failed_service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior="closing_error"
    )
    failed_session = await new_claude_session(failed_service, second_workspace)
    failed_assistant = await failed_service.start_run(
        failed_session,
        "closing error",
        StartRunOptions(
            organization_id=failed_session.organization_id, user_id=user.id
        ),
    )
    await finished_run(failed_service, failed_session)
    failed_assistant.refresh_from_db()
    failed_session.refresh_from_db()
    failed_row = HarnessRunRepository.model.objects.get(
        assistant_message=failed_assistant
    )
    assert failed_row.status == "closing"
    assert failed_assistant.finish == "error"
    assert failed_assistant.error == "Claude run failed."
    assert failed_session.status == "busy"


async def test_claude_unconfirmed_cleanup_retains_run_admission(harness_workspace):
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior="cleanup_pending"
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session,
        "cleanup must remain fenced",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)

    row = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assistant.refresh_from_db()
    session.refresh_from_db()
    assert row.status == "closing"
    assert assistant.finish == "error"
    assert assistant.error == "Claude run failed."
    assert session.status == "busy"
    assert not service.is_running(session.id)


async def test_claude_session_auth_is_owner_bound(harness_workspace):
    connection_id = uuid.uuid4()
    service, _registry, _connections, _events = claude_service(
        connection_id=connection_id
    )
    session = await new_claude_session(service, harness_workspace)

    with pytest.raises(AuthenticationError):
        await service.start_run(
            session,
            "not the owner",
            StartRunOptions(
                organization_id=session.organization_id,
                user_id=harness_workspace.created_by_id + 1000,
            ),
        )
    assert HarnessMessageRepository.list_for_session(session.id) == []


@pytest.mark.parametrize(
    ("behavior", "reason"),
    [
        ("transcript_missing", "is missing"),
        ("transcript_oversized", "exceeds the restore limit"),
    ],
)
async def test_claude_transcript_error_surfaces_safe_recovery_action(
    harness_workspace, behavior, reason
):
    """Only typed transcript errors expose their safe actionable message."""
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior=behavior
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session,
        "resume stored conversation",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)

    assistant.refresh_from_db()
    assert assistant.finish == "error"
    assert assistant.error == str(ClaudeTranscriptError(reason))
    assert "Fork this conversation or start a new session" in assistant.error
    attempt = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assert attempt.status == "error"


async def test_claude_engine_error_is_generic_in_message_and_terminal_attempt(
    harness_workspace,
    caplog,
):
    service, _registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior="error"
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session,
        "fail safely",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)

    assistant.refresh_from_db()
    assert assistant.finish == "error"
    assert assistant.error == "Claude run failed."
    assert "do-not-persist-this-token" not in assistant.error
    assert "do-not-persist-this-token" not in caplog.text
    attempt = HarnessRunRepository.model.objects.get(assistant_message=assistant)
    assert attempt.status == "error"
    assert attempt.error == "Engine run failed."


async def test_claude_abort_finishes_attempt_and_child_projection(harness_workspace):
    service, _registry, _connections, events = claude_service(
        connection_id=uuid.uuid4(), behavior="subagent"
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session,
        "delegate work",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    await finished_run(service, session)

    child = HarnessSession.objects.get(parent_id=session.id)
    child_assistant = HarnessMessage.objects.filter(
        session=child, role="assistant"
    ).get()
    assert child.harness_id == "claude"
    assert child.agent_name == "explore"
    assert child.status == "idle"
    child_user = HarnessMessage.objects.get(session=child, role="user")
    assert child_user.content == "Inspect the code"
    assert child_user.engine_meta == {}
    assert child_assistant.content == "found it"
    assert HarnessPart.objects.filter(
        message=assistant, type="subtask", meta__child_session_id=str(child.id)
    ).exists()
    assert any(name == "harness.subtask_started" for name, _ in events)
    assert any(name == "harness.subtask_finished" for name, _ in events)


async def test_claude_run_hands_the_steering_channel_to_the_engine(
    harness_workspace,
):
    """A message sent mid-run reaches the engine and lands between the texts."""
    service, _registry, _connections, events = claude_service(
        connection_id=uuid.uuid4(), behavior="steer"
    )
    session = await new_claude_session(service, harness_workspace)
    await service.start_run(
        session,
        "start working",
        StartRunOptions(
            organization_id=session.organization_id,
            user_id=harness_workspace.created_by_id,
        ),
    )
    entry = await service.steer_run(
        session, "also add tests", user_id=harness_workspace.created_by_id
    )
    await finished_run(service, session)

    parts = list(
        HarnessPart.objects.filter(message__session_id=session.id).order_by(
            "message__position", "position"
        )
    )
    kinds = [part.type for part in parts]
    steer_index = kinds.index("steer")
    assert "text" in kinds[:steer_index]
    assert "text" in kinds[steer_index + 1 :]
    assert parts[steer_index].output == "also add tests"
    assert parts[steer_index].call_id == entry.id
    assert service.list_pending_steers(session.id) == []
    assert any(
        name == FRONTEND_EVENT_PART and data["delta"].get("steer") == "also add tests"
        for name, data in events
    )
    fresh = HarnessSession.objects.get(id=session.id)
    assert fresh.status == "idle"


async def test_account_revocation_stops_claude_owner_and_releases_attempt(
    harness_workspace,
):
    """A deleted Claude account cancels the engine through its lease cleanup."""
    from apps.harness.models.provider_turns import ProviderTurn
    from apps.harness.provider_accounts.service import ProviderAccountService

    service, registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior="cancel"
    )
    session = await new_claude_session(service, harness_workspace)
    assistant = await service.start_run(
        session, "wait", StartRunOptions(user_id=harness_workspace.created_by_id)
    )
    owner = run_task(service, session)
    # Account revocation must target a live, bound owner, not engine construction.
    await asyncio.wait_for(registry.ready.wait(), timeout=10)
    assert registry.created
    turn = ProviderTurn.objects.get(assistant_message_id=assistant.id)
    account_id = turn.account_ids["claude-agent"]
    from asgiref.sync import sync_to_async

    await sync_to_async(ProviderAccountService().delete_account)(
        session.organization_id, harness_workspace.created_by_id, account_id
    )
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(owner), timeout=10)
    assistant.refresh_from_db()
    assert assistant.finish == "aborted"
    assert "no longer shared" in assistant.error
    assert (
        HarnessRunRepository.model.objects.get(assistant_message_id=assistant.id).status
        == "interrupted"
    )
    assert HarnessRunRepository.get_open_for_session(session.id) is None
    for _ in range(50):
        turn.refresh_from_db()
        if not turn.active:
            break
        await asyncio.sleep(0.02)
    assert not turn.active


async def test_claude_followup_resolves_new_active_account_without_losing_resume(
    harness_workspace,
):
    """The run's auth changes between turns while its external transcript stays."""
    from apps.harness.provider_accounts.service import ProviderAccountService

    service, registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4()
    )
    # Use the real account authorization resolver, the execution engine is local.
    from apps.harness.engines.connections import EngineConnectionService

    session = await new_claude_session(service, harness_workspace)
    service._engine_connections = EngineConnectionService()
    accounts = ProviderAccountService()
    second = accounts.save_account(
        organization_id=session.organization_id,
        user=harness_workspace.created_by,
        provider="claude-agent",
        payload={"label": "Second", "auth_type": "api_token", "token": "second-token"},
    )
    await service.start_run(
        session, "first", StartRunOptions(user_id=harness_workspace.created_by_id)
    )
    await finished_run(service, session)
    session.refresh_from_db()
    resume = session.external_session_id
    assert resume
    accounts.select_account(
        session.organization_id,
        harness_workspace.created_by_id,
        "claude-agent",
        second.id,
    )
    await service.start_run(
        session, "second", StartRunOptions(user_id=harness_workspace.created_by_id)
    )
    await finished_run(service, session)
    assert registry.created[0][1]["auth_env"] == {
        "ANTHROPIC_API_KEY": "test-claude-token"
    }
    assert registry.created[1][1]["auth_env"] == {"ANTHROPIC_API_KEY": "second-token"}
    assert registry.created[1][1]["external_session_id"] == resume


@pytest.mark.parametrize("behavior", ["success", "error"])
async def test_late_claude_steer_uses_a_new_provider_turn_after_settlement(
    harness_workspace, monkeypatch, behavior
):
    """Late input survives success/error cleanup without inheriting old accounts."""
    from apps.harness.engines.connections import EngineConnectionService
    from apps.harness.models.provider_turns import ProviderTurn
    from apps.harness.provider_accounts.service import ProviderAccountService

    service, registry, _connections, _events = claude_service(
        connection_id=uuid.uuid4(), behavior=behavior
    )
    session = await new_claude_session(service, harness_workspace)
    service._engine_connections = EngineConnectionService()
    accounts = ProviderAccountService()
    second = accounts.save_account(
        organization_id=session.organization_id,
        user=harness_workspace.created_by,
        provider="claude-agent",
        payload={"label": "Second", "auth_type": "api_token", "token": "second-token"},
    )
    feed_ended = asyncio.Event()
    release = asyncio.Event()
    original_run = FakeClaudeEngine.run

    async def hold_first_run(self, prompt, agent, model, mode, opts):
        if prompt == "first":
            assert opts.steering is not None
            opts.steering.end_feed()
            feed_ended.set()
            await release.wait()
        return await original_run(self, prompt, agent, model, mode, opts)

    monkeypatch.setattr(FakeClaudeEngine, "run", hold_first_run)
    first = await service.start_run(
        session, "first", StartRunOptions(user_id=harness_workspace.created_by_id)
    )
    owner = run_task(service, session)
    await asyncio.wait_for(feed_ended.wait(), timeout=10)
    first_turn = ProviderTurn.objects.get(assistant_message_id=first.id)
    accounts.select_account(
        session.organization_id,
        harness_workspace.created_by_id,
        "claude-agent",
        second.id,
    )
    await service.steer_run(
        session, "after the fact", user_id=harness_workspace.created_by_id
    )
    registry.behavior = "success"
    release.set()
    await owner

    async with asyncio.timeout(10):
        while True:
            messages = HarnessMessageRepository.list_for_session(session.id)
            if len(messages) == 4 and not service.is_running(session.id):
                break
            await asyncio.sleep(0.02)

    assert [message.content for message in messages if message.role == "user"] == [
        "first",
        "after the fact",
    ]
    first_turn.refresh_from_db()
    second_turn = ProviderTurn.objects.get(assistant_message_id=messages[-1].id)
    assert first_turn.id != second_turn.id
    assert first_turn.account_ids["claude-agent"] != str(second.id)
    assert second_turn.account_ids["claude-agent"] == str(second.id)
    assert not first_turn.active
    assert not second_turn.active
    assert first_turn.holder_tokens == second_turn.holder_tokens == []
    assert registry.created[0][1]["auth_env"] == {
        "ANTHROPIC_API_KEY": "test-claude-token"
    }
    assert registry.created[1][1]["auth_env"] == {"ANTHROPIC_API_KEY": "second-token"}
    session.refresh_from_db()
    assert registry.created[1][1]["external_session_id"] == session.external_session_id
    assert service.list_pending_steers(session.id) == []
    assert service.provider_turn_roots == {}
