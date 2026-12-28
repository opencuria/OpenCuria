"""Live steering: queue semantics, native loop injection, service lifecycle."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async
from django.db import DataError

from apps.harness.contracts.engine import RunOptions
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.contracts.steering import NO_ACTIVE_RUN_CODE
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.native.provider_steps import ModelBinding
from apps.harness.native.runner import HarnessRunner
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.service import PermissionService
from apps.harness.provider_accounts.resolver import StaticModelResolver
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ProviderAdapter,
    ToolSchema,
    Usage,
)
from apps.harness.repositories.commands import SteeringSnapshotRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.run_fence import RunOwnershipLostError
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.skill_selection import resolve_message_skills
from apps.harness.runs.steering import FRONTEND_EVENT_STEER_QUEUE
from apps.harness.runs.timeline import FRONTEND_EVENT_PART
from apps.harness.services import HarnessService
from apps.harness.tools import default_tool_registry
from apps.plugins.models import PluginSkill
from apps.plugins.services.skills import PluginSkillService
from common.exceptions import ConflictError, NotFoundError
from tests.apps.harness.contracts.steering_fixtures import recording_channel
from tests.apps.harness.engines.claude.service_fixtures import personal_skill
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import (
    finish_run,
    parts_for_session,
    poll_until,
)
from tests.apps.runners.factories import create_member

# -- native runner ----------------------------------------------------------


class ScriptedProvider(ProviderAdapter):
    """Plays canned steps and runs a hook before each model call."""

    name = "fake"

    def __init__(self, steps: list[list[Delta]], before_call=None) -> None:
        self._steps = [list(step) for step in steps]
        self._before_call = before_call
        self.seen: list[list[LLMMessage]] = []

    async def chat_stream(
        self,
        model: str,
        messages: list[LLMMessage],
        tools: list[ToolSchema],
        opts: ChatOptions | None = None,
    ) -> AsyncIterator[Delta]:
        index = len(self.seen)
        self.seen.append(list(messages))
        if self._before_call is not None:
            await self._before_call(index)
        step = self._steps.pop(0) if self._steps else [Delta(text="done")]
        for delta in step:
            yield delta


def _read_step(call_id: str = "c1") -> list[Delta]:
    return [
        Delta(
            tool_calls=(
                {
                    "index": 0,
                    "id": call_id,
                    "name": "read",
                    "arguments": json.dumps({"path": "a.txt"}),
                },
            ),
            usage=Usage(2, 3, 5),
        )
    ]


def _answer_step(text: str) -> list[Delta]:
    return [Delta(text=text, usage=Usage(1, 1, 2))]


def _runner(provider: ScriptedProvider) -> HarnessRunner:
    async def emit(_event: dict[str, Any]) -> None:
        return None

    return HarnessRunner(
        models=ModelBinding(StaticModelResolver(provider).resolve),
        tools=default_tool_registry(),
        evaluator=PermissionEvaluator(global_rules={"*": "allow"}),
        accessor=FakeAccessor(files={"/workspace/a.txt": b"hi"}),
        emit=emit,
    )


async def test_steer_joins_the_conversation_after_the_tool_results() -> None:
    channel, batches = recording_channel()

    async def steer_during_first_step(index: int) -> None:
        if index == 0:
            channel.submit("also check b.txt")

    provider = ScriptedProvider(
        [_read_step(), _answer_step("all done")], before_call=steer_during_first_step
    )
    result = await _runner(provider).run(
        "go", "build", "m", "build", RunOptions(steering=channel)
    )
    assert result.output == "all done"
    assert batches == [["also check b.txt"]]
    second_call = provider.seen[1]
    assert [message.role for message in second_call[-3:]] == [
        "assistant",
        "tool",
        "user",
    ]
    assert second_call[-1].content == "also check b.txt"


async def test_steer_during_the_final_answer_keeps_the_turn_going() -> None:
    channel, _ = recording_channel()

    async def steer_during_answer(index: int) -> None:
        if index == 0:
            channel.submit("one more thing")

    provider = ScriptedProvider(
        [_answer_step("first answer"), _answer_step("second answer")],
        before_call=steer_during_answer,
    )
    result = await _runner(provider).run(
        "go", "build", "m", "build", RunOptions(steering=channel)
    )
    assert result.steps == 2
    assert result.output == "second answer"
    roles = [message.role for message in provider.seen[1][-2:]]
    assert roles == ["assistant", "user"]
    assert provider.seen[1][-1].content == "one more thing"
    assert channel.pending() == []


# -- service ----------------------------------------------------------------


def _service(
    provider: ScriptedProvider,
) -> tuple[HarnessService, list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []

    async def emit(event: str, data: dict[str, Any]) -> None:
        events.append({"event": event, **data})

    service = HarnessService(
        permissions=PermissionService(
            evaluator=PermissionEvaluator(global_rules={"*": "allow"})
        ),
        emit=emit,
        provider_factory=lambda _org: provider,
    )
    return service, events


def _new_session(workspace):
    return HarnessSessionRepository.create(
        workspace_id=workspace.id,
        organization_id=workspace.organization_id,
        title="steer me",
        agent_name="build",
        mode="build",
        model="fake-model",
    )


def _queue_snapshots(events: list[dict[str, Any]]) -> list[list[str]]:
    return [
        [steer["content"] for steer in event["steers"]]
        for event in events
        if event["event"] == FRONTEND_EVENT_STEER_QUEUE
    ]


async def _start(
    service: HarnessService, session, workspace, skill_ids: list[str] | None = None
) -> None:
    await service.start_run(
        session,
        "start the work",
        StartRunOptions(
            organization_id=workspace.organization_id,
            workspace_id=str(workspace.id),
            user_id=workspace.created_by_id,
            skill_ids=skill_ids or [],
        ),
    )


async def _skill_text(workspace, *skills: PluginSkill) -> str:
    """Return the text the model gets ahead of a message with *skills*."""
    resolved = await sync_to_async(resolve_message_skills)(
        PluginSkillService(),
        [str(skill.id) for skill in skills],
        user_id=workspace.created_by_id,
        organization_id=workspace.organization_id,
    )
    return resolved.context


@dataclass
class _HeldRun:
    """A started run whose first model call waits for ``gate``."""

    service: HarnessService
    events: list[dict[str, Any]]
    provider: ScriptedProvider
    session: Any
    gate: asyncio.Event

    async def finish(self) -> None:
        self.gate.set()
        await finish_run(self.service, self.session.id)


async def _start_held_run(workspace, skill_ids: list[str] | None = None) -> _HeldRun:
    gate = asyncio.Event()
    started = asyncio.Event()

    async def hold_first_call(index: int) -> None:
        if index == 0:
            started.set()
            await gate.wait()

    provider = ScriptedProvider(
        [_read_step(), _answer_step("finished")], before_call=hold_first_call
    )
    service, events = _service(provider)
    session = _new_session(workspace)
    await _start(service, session, workspace, skill_ids)
    await asyncio.wait_for(started.wait(), timeout=2)
    return _HeldRun(service, events, provider, session, gate)


@pytest.mark.django_db(transaction=True)
async def test_steer_is_persisted_in_order_and_seen_by_the_model(
    harness_workspace,
) -> None:
    run = await _start_held_run(harness_workspace)
    service, session, provider = run.service, run.session, run.provider

    entry = await service.steer_run(
        session, "  prefer tabs  ", user_id=harness_workspace.created_by_id
    )
    assert entry.content == "prefer tabs"
    assert [item.content for item in service.list_pending_steers(session.id)] == [
        "prefer tabs"
    ]
    await run.finish()

    # The model saw it after the tool result, before its next answer.
    assert provider.seen[1][-1].role == "user"
    assert provider.seen[1][-1].content == "prefer tabs"

    assistant = HarnessMessageRepository.list_for_session(session.id)[-1]
    parts = parts_for_session(session.id)
    kinds = [part.type for part in parts if part.message_id == assistant.id]
    steer_index = kinds.index("steer")
    assert "tool" in kinds[:steer_index]
    assert "text" in kinds[steer_index + 1 :]
    steer_part = next(part for part in parts if part.type == "steer")
    assert steer_part.output == "prefer tabs"
    assert steer_part.state == "completed"
    assert steer_part.call_id == entry.id
    # The steer is not part of the assistant's own answer.
    assert "prefer tabs" not in (assistant.content or "")

    delivered = [
        event
        for event in run.events
        if event["event"] == FRONTEND_EVENT_PART
        and event["delta"].get("steer") == "prefer tabs"
    ]
    assert len(delivered) == 1
    assert delivered[0]["delta"]["steer_id"] == entry.id
    assert delivered[0]["part_id"] == str(steer_part.id)
    assert _queue_snapshots(run.events) == [["prefer tabs"], []]

    # Replay for the next turn keeps the interjection between the answers.
    history = await service.history.build(session)
    assert [message.role for message in history] == [
        "user",
        "assistant",
        "tool",
        "user",
        "assistant",
    ]
    assert history[3].content == "prefer tabs"


@pytest.mark.django_db(transaction=True)
async def test_skills_reach_the_model_only_with_their_own_message(
    harness_workspace,
) -> None:
    """Prompt, steer and next prompt each carry just what was selected for them."""
    owner = harness_workspace.created_by_id
    review, brief = [
        await sync_to_async(personal_skill)(harness_workspace, name, body)
        for name, body in (("Review", "Read every file."), ("Brief", "One sentence."))
    ]
    run = await _start_held_run(harness_workspace, skill_ids=[str(review.id)])
    service, session, provider = run.service, run.session, run.provider

    entry = await service.steer_run(
        session,
        "summarize",
        user_id=owner,
        skill_ids=[str(brief.id)],
        client_message_ids=["m-1"],
    )
    assert entry.to_payload()["skill_ids"] == [str(brief.id)]
    await run.finish()
    await service.start_run(session, "thanks", StartRunOptions(user_id=owner))
    await finish_run(service, session.id)

    review_text = await _skill_text(harness_workspace, review)
    brief_text = await _skill_text(harness_workspace, brief)
    system, prompt = provider.seen[0]
    assert "Read every file." not in str(system.content)
    assert prompt.content == f"{review_text}start the work"
    assert provider.seen[1][-1].content == f"{brief_text}summarize"
    # Later turns replay both where they were sent and select nothing.
    assert [row.content for row in provider.seen[2] if row.role == "user"] == [
        f"{review_text}start the work",
        f"{brief_text}summarize",
        "thanks",
    ]

    [steer] = [part for part in parts_for_session(session.id) if part.type == "steer"]
    assert steer.output == "summarize"
    assert steer.meta["skill_ids"] == [str(brief.id)]
    assert steer.meta["client_message_ids"] == ["m-1"]
    [delivered] = [
        event["delta"]
        for event in run.events
        if event["event"] == FRONTEND_EVENT_PART and "steer" in event["delta"]
    ]
    assert delivered == {
        "steer": "summarize",
        "steer_id": entry.id,
        "skill_ids": [str(brief.id)],
        "client_message_ids": ["m-1"],
    }


@pytest.mark.django_db(transaction=True)
async def test_a_steer_with_an_unusable_skill_is_refused(harness_workspace) -> None:
    run = await _start_held_run(harness_workspace)

    with pytest.raises(ValueError, match="not found or not accessible"):
        await run.service.steer_run(
            run.session,
            "summarize",
            user_id=harness_workspace.created_by_id,
            skill_ids=[str(uuid.uuid4())],
        )

    assert run.service.list_pending_steers(run.session.id) == []
    await run.finish()


def _fail_to_save_the_queue_once(monkeypatch, error: Exception) -> None:
    save, errors = SteeringSnapshotRepository.set, [error]

    def fail_once(session_id: uuid.UUID, entries: list[dict[str, str]]) -> None:
        if errors:
            raise errors.pop()
        save(session_id, entries)

    monkeypatch.setattr(SteeringSnapshotRepository, "set", staticmethod(fail_once))


@pytest.mark.django_db(transaction=True)
async def test_what_became_of_a_steer_stands_although_its_queue_is_not_saved(
    harness_workspace, monkeypatch
) -> None:
    """Told of a failure its sender would send it again, or lose what came back."""
    run = await _start_held_run(harness_workspace)
    _fail_to_save_the_queue_once(monkeypatch, DataError("broken"))
    sender = harness_workspace.created_by_id
    entry = await run.service.steer_run(run.session, "only once", user_id=sender)
    assert run.service.list_pending_steers(run.session.id) == [entry]
    other = await run.service.steer_run(run.session, "never mind")
    _fail_to_save_the_queue_once(monkeypatch, DataError("broken"))
    assert await run.service.withdraw_steer(run.session, other.id) == other
    await run.finish()
    parts = parts_for_session(run.session.id)
    assert [part.output for part in parts if part.type == "steer"] == ["only once"]


@pytest.mark.django_db(transaction=True)
async def test_a_steer_into_a_run_that_another_worker_took_over_is_refused(
    harness_workspace, monkeypatch
) -> None:
    """The request then goes on to the run's owner."""
    run = await _start_held_run(harness_workspace)
    _fail_to_save_the_queue_once(monkeypatch, RunOwnershipLostError())
    with pytest.raises(RunOwnershipLostError):
        await run.service.steer_run(run.session, "go on")
    await run.finish()


@pytest.mark.django_db(transaction=True)
async def test_steer_requires_an_active_run_and_a_root_session(
    harness_workspace,
) -> None:
    service, _ = _service(ScriptedProvider([_answer_step("hi")]))
    session = _new_session(harness_workspace)
    with pytest.raises(ConflictError) as idle:
        await service.steer_run(session, "hello?")
    assert idle.value.code == NO_ACTIVE_RUN_CODE

    child = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        title="child",
        agent_name="general",
        mode="build",
        model="fake-model",
        parent_id=session.id,
    )
    with pytest.raises(ValueError, match="subagent"):
        await service.steer_run(child, "hello?")


@pytest.mark.django_db(transaction=True)
async def test_withdrawn_steer_never_reaches_the_model(harness_workspace) -> None:
    run = await _start_held_run(harness_workspace)
    service, session, provider = run.service, run.session, run.provider

    entry = await service.steer_run(
        session, "never mind", user_id=harness_workspace.created_by_id
    )
    withdrawn = await service.withdraw_steer(session, entry.id)
    assert withdrawn.content == "never mind"
    with pytest.raises(NotFoundError):
        await service.withdraw_steer(session, entry.id)
    await run.finish()

    assert all(message.content != "never mind" for message in provider.seen[1])
    assert not [part for part in parts_for_session(session.id) if part.type == "steer"]
    assert _queue_snapshots(run.events) == [["never mind"], []]


@pytest.mark.django_db(transaction=True)
async def test_steer_that_arrives_too_late_starts_a_follow_up_run(
    harness_workspace,
) -> None:
    session = _new_session(harness_workspace)
    owner = harness_workspace.created_by_id
    kept, deleted = [
        await sync_to_async(personal_skill)(harness_workspace, name, f"{name} body.")
        for name in ("Kept", "Deleted")
    ]

    async def end_feed_then_steer(index: int) -> None:
        if index == 0:
            # Simulates a message landing once the engine stopped reading.
            channel = service.collaborators.steering().channel(session.id)
            assert channel is not None
            channel.end_feed()
            await service.steer_run(
                session,
                "after the fact",
                user_id=owner,
                skill_ids=[str(deleted.id), str(kept.id)],
            )
            # A skill deleted meanwhile must not cost the user the message.
            await sync_to_async(PluginSkill.objects.filter(id=deleted.id).delete)()

    provider = ScriptedProvider(
        [_answer_step("first"), _answer_step("second")],
        before_call=end_feed_then_steer,
    )
    service, events = _service(provider)
    await _start(service, session, harness_workspace)
    await finish_run(service, session.id)

    async def settled() -> bool:
        refreshed = HarnessSessionRepository.get_by_id(session.id)
        users = [
            message
            for message in HarnessMessageRepository.list_for_session(session.id)
            if message.role == "user"
        ]
        return (
            refreshed is not None
            and refreshed.status == "idle"
            and len(users) == 2
            and not service.is_running(session.id)
            and _queue_snapshots(events)[-1] == []
        )

    for _ in range(150):
        if await settled():
            break
        await asyncio.sleep(0.02)
    assert await settled()
    users = [
        message.content
        for message in HarnessMessageRepository.list_for_session(session.id)
        if message.role == "user"
    ]
    assert users == ["start the work", "after the fact"]
    # The follow-up is a regular run: the model saw the message as a new prompt.
    kept_text = await _skill_text(harness_workspace, kept)
    assert provider.seen[1][-1].content == f"{kept_text}after the fact"


@pytest.mark.django_db(transaction=True)
async def test_another_members_message_becomes_a_turn_of_their_own(
    harness_workspace,
) -> None:
    """The running turn acts with the rights of whoever started it."""
    member = await sync_to_async(create_member)(harness_workspace.organization)
    run = await _start_held_run(harness_workspace)
    service, session, provider = run.service, run.session, run.provider
    owner = harness_workspace.created_by_id

    await service.steer_run(session, "use my rights", user_id=owner)
    await service.steer_run(session, "use their rights", user_id=member.id)
    await run.finish()

    def turns() -> list[tuple[int | None, str]]:
        rows = HarnessRun.objects.filter(session=session).order_by("created_at")
        return [(row.initiated_by_id, row.status) for row in rows]

    await poll_until(
        lambda: turns() == [(owner, "completed"), (member.id, "completed")]
    )
    first, second = provider.seen[1], provider.seen[2]
    assert first[-1].content == "use my rights"
    assert all(message.content != "use their rights" for message in first)
    assert second[-1].content == "use their rights"


@pytest.mark.django_db(transaction=True)
async def test_messages_left_behind_are_one_turn_per_sender(harness_workspace) -> None:
    service, _ = _service(ScriptedProvider([]))
    session = _new_session(harness_workspace)
    left = AsyncMock()
    service.leave_message = left
    channel, _ = recording_channel()
    for user_id, content in ((1, "a"), (2, "b"), (1, "c")):
        channel.submit(content, user_id=user_id)

    async def settle_run() -> None:
        service.collaborators.steering().schedule_followup(session, channel.close())

    await service.background.shutdown(settle_run)

    assert [(call.args[2].user_id, call.args[1]) for call in left.await_args_list] == [
        (1, "a\n\nc"),
        (2, "b"),
    ]


@pytest.mark.django_db(transaction=True)
async def test_a_stopping_worker_leaves_late_steers_to_the_next_one(
    harness_workspace,
) -> None:
    """They were accepted: the stop of the process must not lose them."""
    service, events = _service(ScriptedProvider([]))
    session = _new_session(harness_workspace)
    left = AsyncMock()
    service.leave_message = left
    channel, _ = recording_channel()
    user_id = harness_workspace.created_by_id
    channel.submit("first", user_id=user_id, client_message_ids=("m-1",))
    unnamed = channel.submit("second", user_id=user_id)

    async def settle_run() -> None:
        service.collaborators.steering().schedule_followup(session, channel.close())

    await service.background.shutdown(settle_run)

    assert left.await_args is not None
    chat, prompt, options = left.await_args.args
    assert (chat.id, prompt) == (session.id, "first\n\nsecond")
    assert options.user_id == user_id
    assert options.organization_id == session.organization_id
    # A client recognises both in the one message they become.
    assert options.client_message_ids == ["m-1", unnamed.id]
    assert _queue_snapshots(events) == [[]]


@pytest.mark.django_db(transaction=True)
async def test_stop_discards_queued_steers_without_a_follow_up(
    harness_workspace,
) -> None:
    gate = asyncio.Event()
    started = asyncio.Event()

    async def hold_first_call(index: int) -> None:
        started.set()
        await gate.wait()

    provider = ScriptedProvider([_answer_step("never")], before_call=hold_first_call)
    service, events = _service(provider)
    session = _new_session(harness_workspace)
    await _start(service, session, harness_workspace)
    await asyncio.wait_for(started.wait(), timeout=2)
    await service.steer_run(session, "queued", user_id=harness_workspace.created_by_id)

    await service.abort_run(session.id)
    await poll_until(lambda: _queue_snapshots(events)[-1:] == [[]])
    await asyncio.sleep(0.1)  # A follow-up run would start now.

    users = [
        message
        for message in HarnessMessageRepository.list_for_session(session.id)
        if message.role == "user"
    ]
    assert [message.content for message in users] == ["start the work"]
    assert not service.is_running(session.id)
    with pytest.raises(ConflictError):
        await service.steer_run(session, "after stop")


@pytest.mark.django_db(transaction=True)
async def test_unconfirmed_cleanup_discards_the_queue_and_tells_clients(
    harness_workspace,
) -> None:
    service, events = _service(ScriptedProvider([_answer_step("unused")]))
    session = _new_session(harness_workspace)
    key = str(session.id)
    channel, _ = recording_channel()
    channel.submit("will never be delivered")
    service.run_registry.attach_context(
        key,
        {
            "steering": channel,
            "workspace_id": str(harness_workspace.id),
        },
    )

    service.drop_run_tracking(key)
    await poll_until(lambda: _queue_snapshots(events))

    assert channel.closed
    assert channel.pending() == []
    assert service.run_registry.get(key) is None
    assert _queue_snapshots(events) == [[]]
    # No follow-up run: the cleanup of the previous run is unconfirmed.
    assert not service.is_running(session.id)
