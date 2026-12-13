"""Tests for brief session recaps focused on the user's requests."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace
from typing import Any, Unpack
from unittest.mock import AsyncMock, Mock

import pytest
from asgiref.sync import sync_to_async

from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessMessageRole,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.provider_turns.service import ProviderTurnService
from apps.harness.providers.base import Delta, ProviderAdapter, Usage
from apps.harness.providers.openrouter import OpenRouterAdapter
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from apps.harness.sessions.metadata import (
    SessionMetadataService,
    TurnAuthority,
    _normalize_generated_summary,
)
from apps.harness.todos.domain import TodoItem
from apps.harness.todos.repositories import TodoRepository
from tests.apps.harness.support.helpers import finish_run, stored_session
from tests.support.rendered_logs import SECRET, rendered_logs

SENTENCE = "Login-Fehler und zugehörige Tests korrigieren."


class RoleProvider(ProviderAdapter):
    """Answers the summary agent with a sentence, everything else with prose."""

    name = "fake"

    def __init__(self) -> None:
        self.summary_inputs: list[str] = []

    async def chat_stream(self, model, messages, tools, opts=None):
        """Pick the answer by the agent's system prompt."""
        system = str(messages[0].content or "")
        if "Summarize what the user wanted" in system:
            self.summary_inputs.append(str(messages[-1].content or ""))
            yield Delta(text=SENTENCE, usage=Usage(1, 1, 2))
        elif "short title" in system:
            yield Delta(text="Login fix", usage=Usage(1, 1, 2))
        else:
            yield Delta(text="I fixed the login bug.", usage=Usage(1, 1, 2))


async def _drop_emit(event: str, data: dict[str, Any]) -> None:
    return None


def _service(provider: ProviderAdapter, emit=_drop_emit) -> HarnessService:
    return HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=emit,
        provider_factory=lambda _org: provider,
    )


async def _generate(
    service: SessionMetadataService,
    follower: str,
    session: HarnessSession,
    assistant: HarnessMessage,
    **authority: Unpack[TurnAuthority],
) -> None:
    """Generate the title (for the prompt "Fix login") or the summary."""
    if follower == "title":
        await service.generate_title(
            session_id=session.id,
            prompt="Fix login",
            organization_id=session.organization_id,
            **authority,
        )
    else:
        await service.generate_summary(
            session_id=session.id,
            assistant_id=assistant.id,
            workspace_id=session.workspace_id,
            organization_id=session.organization_id,
            **authority,
        )


def _metadata_service(
    provider: ProviderAdapter | None, emit=_drop_emit
) -> SessionMetadataService:
    """Exercise metadata without constructing session run orchestration."""

    async def emit_metadata(
        event: str, data: dict[str, Any], workspace_id: str
    ) -> None:
        await emit(event, data)

    async def conversations_changed(workspace_id: uuid.UUID) -> None:
        await emit("harness.conversations_changed", {"workspace_id": str(workspace_id)})

    return SessionMetadataService(
        emit=emit_metadata,
        conversations_changed=conversations_changed,
        provider_factory=(lambda _org: provider) if provider is not None else None,
    )


def _configure_small_model(workspace) -> None:
    ProviderConfigService().save_config(
        organization_id=workspace.runner.organization_id,
        small_model="openrouter/small-model",
    )


def _session_with_answer(workspace, *, harness_id: str = "native", **message):
    """Idle root session with one finished user/assistant exchange."""
    session = HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.runner.organization_id,
        title="Fix login",
        agent_name="build",
        mode="build",
        model="big-model",
        harness_id=harness_id,
    )
    HarnessMessageRepository.create(
        session_id=session.id, role=HarnessMessageRole.USER, content="Fix the login"
    )
    assistant = HarnessMessageRepository.create(
        session_id=session.id,
        role=HarnessMessageRole.ASSISTANT,
        content=message.get("content", "Fixed the login bug in auth.py."),
    )
    HarnessMessageRepository.complete(
        assistant,
        finish=message.get("finish", "stop"),
        error=message.get("error", ""),
    )
    return session, assistant


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Bug fixed, review next.  ", "Bug fixed, review next."),
        ('"Bug fixed, review next."', "Bug fixed, review next."),
        ("**Bug fixed**, `review` next.", "Bug fixed, review next."),
        ("Bug fixed.\n\nNext: review the diff.", "Bug fixed."),
        ("\n\n", ""),
        ("", ""),
    ],
)
def test_normalize_generated_summary(raw: str, expected: str) -> None:
    """Output is reduced to one plain line without wrapping quotes."""
    assert _normalize_generated_summary(raw) == expected


@pytest.mark.django_db
def test_set_summary_for_turn_only_applies_to_latest_idle_turn(harness_workspace):
    """A slow generation must not overwrite a newer run or a busy session."""
    session, first = _session_with_answer(harness_workspace)
    second = HarnessMessageRepository.create(
        session_id=session.id, role=HarnessMessageRole.ASSISTANT, content="again"
    )

    assert not HarnessSessionRepository.set_summary_for_turn(
        session.id, first.id, "outdated"
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.BUSY)
    assert not HarnessSessionRepository.set_summary_for_turn(
        session.id, second.id, "busy"
    )
    HarnessSessionRepository.mark_status(session, HarnessSessionStatus.IDLE)
    assert HarnessSessionRepository.set_summary_for_turn(
        session.id, second.id, "  current  "
    )
    assert HarnessSession.objects.get(id=session.id).summary == "current"


@pytest.mark.django_db
def test_summary_material_carries_all_requests_and_closing_replies(
    harness_workspace, django_assert_num_queries
):
    """The whole conversation stays ordered, without Worked or status material."""
    session, first = _session_with_answer(
        harness_workspace, content="aggregate content must not leak"
    )
    HarnessPartRepository.create(
        message_id=first.id, type="text", output="I will inspect the login."
    )
    HarnessPartRepository.create(
        message_id=first.id, type="tool", output="private tool output"
    )
    HarnessPartRepository.create(
        message_id=first.id, type="text", output="Fixed the login bug."
    )
    HarnessMessageRepository.create(
        session_id=session.id, role="user", content="Also cover logout with tests."
    )
    second = HarnessMessageRepository.create(
        session_id=session.id, role="assistant", content="more aggregate content"
    )
    for part_type, text in [
        ("text", "Working on tests"),
        ("reasoning", "private reasoning"),
        ("steer", "Only regression tests, please."),
        ("text", "Tests cover both cases."),
        ("step-finish", ""),
    ]:
        HarnessPartRepository.create(
            message_id=second.id, type=part_type, output=text, state="completed"
        )
    HarnessMessageRepository.complete(second, finish="error", error="private error")
    TodoRepository().save(
        str(session.id), [TodoItem(content="unrelated next step", status="pending")]
    )
    # A slow recap may not include a newer turn or another session.
    HarnessMessageRepository.create(
        session_id=session.id, role="user", content="Future request"
    )
    _session_with_answer(harness_workspace, content="Other session answer")

    with django_assert_num_queries(2):
        material = _metadata_service(RoleProvider()).summary_material(
            session.id, second.id
        )

    assert material == (
        "User:\nFix the login\n\n"
        "Agent's final reply:\nFixed the login bug.\n\n"
        "User:\nAlso cover logout with tests.\n\n"
        "User:\nOnly regression tests, please.\n\n"
        "Agent's final reply:\nTests cover both cases."
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        ([], ""),
        ([("text", "Final "), ("text", "answer")], "Final answer"),
        ([("text", "Working"), ("tool", "private result")], ""),
        ([("text", "Working"), ("tool", "private"), ("text", "")], ""),
        ([("reasoning", "private thoughts")], ""),
        ([("compaction", "private checkpoint")], ""),
        ([("tool", "private"), ("compaction", "private"), ("text", "Final")], "Final"),
        ([("text", "Old prose"), ("compaction", "private")], ""),
        ([("text", "Old prose"), ("steer", "Use pnpm")], ""),
        (
            [
                ("text", "Earlier response"),
                ("agent", "private plan"),
                ("tool", "private result"),
                ("text", "Intermediate note"),
                ("agent", "private plan"),
                ("reasoning", "private thoughts"),
                ("text", "Final "),
                ("text", "answer"),
                ("step-finish", ""),
            ],
            "Final answer",
        ),
    ],
)
def test_summary_material_only_uses_final_prose(harness_workspace, parts, expected):
    """Mirror the final-answer selection used by the chat's copy action."""
    session, assistant = _session_with_answer(
        harness_workspace, content="aggregate content must not leak"
    )
    for part_type, output in parts:
        HarnessPartRepository.create(
            message_id=assistant.id, type=part_type, output=output, state="completed"
        )
    material = _metadata_service(RoleProvider()).summary_material(
        session.id, assistant.id
    )
    user = "User:\nFix the login"
    if any(part_type == "steer" for part_type, _ in parts):
        user += "\n\nUser:\nUse pnpm"
    assert material == user + (
        f"\n\nAgent's final reply:\n{expected}" if expected else ""
    )


@pytest.mark.django_db
def test_summary_material_rejects_foreign_missing_or_user_message(
    harness_workspace, django_assert_num_queries
):
    """Only an assistant in the requested session can anchor the recap."""
    session, assistant = _session_with_answer(harness_workspace)
    other, _ = _session_with_answer(harness_workspace)
    service = _metadata_service(RoleProvider())
    user = HarnessMessageRepository.list_for_session(session.id)[0]
    for session_id, anchor_id in (
        (other.id, assistant.id),
        (session.id, uuid.uuid4()),
        (session.id, user.id),
    ):
        with django_assert_num_queries(1):
            assert service.summary_material(session_id, anchor_id) == ""


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("harness_id", ["native", "claude"])
async def test_generate_summary_stores_sentence_for_every_engine(
    harness_workspace, harness_id
) -> None:
    """The org's small model summarizes native and external-engine sessions."""
    _configure_small_model(harness_workspace)
    session, assistant = _session_with_answer(harness_workspace, harness_id=harness_id)
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        events.append((event, data))

    await _metadata_service(RoleProvider(), emit).generate_summary(
        session_id=session.id,
        assistant_id=assistant.id,
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
    )

    assert HarnessSession.objects.get(id=session.id).summary == SENTENCE
    assert events == [
        (
            "harness.session_summary",
            {
                "workspace_id": str(harness_workspace.id),
                "session_id": str(session.id),
                "summary": SENTENCE,
            },
        )
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("follower", ["title", "summary"])
@pytest.mark.parametrize(
    "outcome", ["error", "empty", "revoked_before", "revoked_after"]
)
async def test_metadata_failure_or_revocation_never_writes_or_emits(
    harness_workspace, monkeypatch, follower: str, outcome: str
) -> None:
    """Best-effort metadata cannot mutate a session after failure or revocation."""
    session, assistant = _session_with_answer(harness_workspace)
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        events.append((event, data))

    runner = SimpleNamespace(
        run=AsyncMock(
            return_value=SimpleNamespace(
                output="" if outcome == "empty" else "Generated"
            )
        )
    )
    if outcome == "error":
        runner.run.side_effect = RuntimeError(f"Provider quoted the input: {SECRET}")
    build_runner = AsyncMock(return_value=(runner, "small-model"))
    monkeypatch.setattr(
        "apps.harness.sessions.metadata.build_small_model_runner", build_runner
    )
    reason = Mock(
        side_effect=["revoked"]
        if outcome == "revoked_before"
        else ["", "revoked"]
        if outcome == "revoked_after"
        else ["", "", ""]
    )
    monkeypatch.setattr(ProviderTurnService, "cancellation_reason", reason)
    service = _metadata_service(RoleProvider(), emit)
    with rendered_logs() as logs:
        await _generate(
            service, follower, session, assistant, provider_turn_id=uuid.uuid4()
        )

    if outcome == "error":
        logs.assert_secret_safe(f"harness_{follower}_generation_failed")
    stored = await sync_to_async(stored_session)(session.id)
    assert stored.title == "Fix login"
    assert stored.summary == ""
    assert events == []
    if outcome == "revoked_before":
        build_runner.assert_not_awaited()
    else:
        runner.run.assert_awaited_once()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("follower", ["title", "summary"])
async def test_metadata_rechecks_session_after_generation(
    harness_workspace, monkeypatch, follower: str
) -> None:
    """A rename or newer answer during generation wins over its stale result."""
    session, assistant = _session_with_answer(harness_workspace)
    events: list[tuple[str, dict[str, Any]]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        events.append((event, data))

    async def generate(*args):
        if follower == "title":
            await sync_to_async(HarnessSessionRepository.set_title)(session, "My title")
        else:
            await sync_to_async(HarnessMessageRepository.create)(
                session_id=session.id, role="assistant", content="New answer"
            )
        return SimpleNamespace(output="Stale metadata")

    runner = SimpleNamespace(run=AsyncMock(side_effect=generate))
    monkeypatch.setattr(
        "apps.harness.sessions.metadata.build_small_model_runner",
        AsyncMock(return_value=(runner, "small-model")),
    )
    service = _metadata_service(RoleProvider(), emit)
    await _generate(service, follower, session, assistant)

    stored = await sync_to_async(stored_session)(session.id)
    assert stored.title == ("My title" if follower == "title" else "Fix login")
    assert stored.summary == ""
    assert events == []
    runner.run.assert_awaited_once()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("follower", ["title", "summary"])
async def test_metadata_registers_frozen_account_before_provider_request(
    harness_workspace, provider_account_factory, monkeypatch, follower: str
) -> None:
    """Shared runner composition keeps title/summary authority on the answer."""
    _configure_small_model(harness_workspace)
    account = provider_account_factory("openrouter")
    session, assistant = _session_with_answer(harness_workspace)
    turns = ProviderTurnService()
    account_ids = {"openrouter": str(account.id)}
    turn = turns.admit(
        assistant_message_id=assistant.id,
        organization_id=session.organization_id,
        user_id=harness_workspace.created_by_id,
        account_ids=account_ids,
    )
    provider = RoleProvider()

    async def stream(self, model, messages, tools, opts=None):
        stored_turn = await sync_to_async(turns.get)(turn.id)
        assert stored_turn is not None
        assert stored_turn.used_account_ids == [str(account.id)]
        async for delta in provider.chat_stream(model, messages, tools, opts):
            yield delta

    monkeypatch.setattr(OpenRouterAdapter, "chat_stream", stream)
    monkeypatch.delenv("DJANGO_ALLOW_ASYNC_UNSAFE", raising=False)
    service = _metadata_service(None)
    await _generate(
        service,
        follower,
        session,
        assistant,
        provider_turn_id=turn.id,
        account_ids=account_ids,
        initiated_by_id=harness_workspace.created_by_id,
    )

    stored = await sync_to_async(stored_session)(session.id)
    if follower == "title":
        assert stored.title == "Login fix"
    else:
        assert stored.summary == SENTENCE


@pytest.mark.django_db(transaction=True)
async def test_run_writes_summary_and_next_run_clears_it(harness_workspace) -> None:
    """A finished run gets its sentence; starting the next run drops it again."""
    _configure_small_model(harness_workspace)
    provider = RoleProvider()
    service = _service(provider)
    org_id = harness_workspace.runner.organization_id
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=org_id,
        title="Fix the login",
        agent_name="build",
        mode="build",
        model="big-model",
    )

    async def run(prompt: str) -> None:
        await service.start_run(
            session,
            prompt,
            StartRunOptions(
                organization_id=org_id,
                workspace_id=str(harness_workspace.id),
                user_id=harness_workspace.created_by_id,
            ),
        )
        await finish_run(service, session.id)

    async def stored_summary() -> str:
        for _ in range(40):
            row = HarnessSession.objects.get(id=session.id)
            if row.summary:
                return row.summary
            await asyncio.sleep(0.05)
        return ""

    await run("Fix the login")
    assert await stored_summary() == SENTENCE
    assert "I fixed the login bug." in provider.summary_inputs[0]

    # No small model for the next run: the old sentence must not linger.
    ProviderConfigService().save_config(organization_id=org_id, small_model="")
    await run("And now the logout")
    await asyncio.sleep(0.2)
    assert HarnessSession.objects.get(id=session.id).summary == ""
