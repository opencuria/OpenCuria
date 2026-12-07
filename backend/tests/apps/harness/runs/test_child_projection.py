"""Tests for projecting external engine subagents into persisted child sessions."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from structlog.testing import capture_logs
from typing_extensions import override

from apps.harness.media.tool_media import ToolMediaStore
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.child_projection import (
    ExternalChildProjection,
    ExternalChildProjectionPorts,
)
from apps.harness.runs.state import RunRegistry
from apps.harness.runs.timeline import RunTimeline
from tests.apps.accounts.factories import create_user

pytestmark = pytest.mark.django_db(transaction=True)


async def _drop(_event: Any, _data: dict[str, Any], _workspace_id: str) -> None:
    return None


class Timeline(RunTimeline):
    """Records the settle calls a finished child makes."""

    def __init__(self, registry: RunRegistry) -> None:
        super().__init__(
            messages=HarnessMessageRepository,
            parts=HarnessPartRepository,
            run_context=registry.get_context,
            emit=_drop,
            media=ToolMediaStore(None),
        )
        self.calls: list[tuple[Any, ...]] = []
        self.failing: set[uuid.UUID] = set()

    @override
    async def append_tail_text(
        self, session: HarnessSession, assistant: HarnessMessage, remainder: str
    ) -> None:
        self.calls.append(("tail", session.id, assistant.id, remainder))

    @override
    async def fail_open_parts(
        self,
        assistant: HarnessMessage,
        *,
        state: str,
        output: str,
        session: HarnessSession | None = None,
    ) -> None:
        if assistant.id in self.failing:
            raise RuntimeError("part store unavailable")
        self.calls.append(("fail", assistant.id, state, output, session))

    @override
    async def settle_open_stream_parts(self, assistant: HarnessMessage) -> None:
        self.calls.append(("settle", assistant.id))


class Setup:
    def __init__(self, session: HarnessSession) -> None:
        self.session = session
        self.assistant = HarnessMessageRepository.create(
            session_id=session.id, role="assistant"
        )
        self.registry = RunRegistry()
        self.registry.attach_context(str(session.id), {"session_id": str(session.id)})
        self.timeline = Timeline(self.registry)
        self.forwarded: list[tuple[HarnessSession, HarnessMessage, dict[str, Any]]] = []
        self.dropped: list[str] = []
        self.user_abort = False
        self.projection = ExternalChildProjection(
            ExternalChildProjectionPorts(
                drop_run_tracking=self.dropped.append,
                messages=HarnessMessageRepository,
                on_runner_event=self._forward,
                run_registry=self.registry,
                sessions=HarnessSessionRepository,
                timeline=self.timeline,
                user_abort_requested=lambda _session: self.user_abort,
            )
        )

    async def _forward(
        self, session: HarnessSession, assistant: HarnessMessage, event: dict[str, Any]
    ) -> None:
        self.forwarded.append((session, assistant, event))

    async def start(self, **event: Any) -> dict[str, Any]:
        await self.projection.on_root_event(
            self.session,
            self.assistant,
            {"type": "subtask_started", "subtask_id": "t1", **event},
        )
        return self.forwarded[-1][2]

    async def finish(self, **event: Any) -> dict[str, Any]:
        await self.projection.on_root_event(
            self.session, self.assistant, {"type": "subtask_finished", **event}
        )
        return self.forwarded[-1][2]

    def children(self) -> dict[str, dict[str, Any]]:
        return self.registry.get_context(str(self.session.id))["external_children"]


@pytest.fixture
def setup(harness_workspace) -> Setup:
    owner = create_user(f"child-owner-{uuid.uuid4().hex[:8]}@example.com", "x")
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.runner.organization_id,
        title="Root",
        mode="plan",
        agent_name="plan",
        model="opus",
        reasoning_effort="medium",
        skill_ids=["skill-1"],
        harness_id="claude",
        created_by_id=owner.id,
    )
    return Setup(session)


def _messages(session_id: uuid.UUID) -> list[HarnessMessage]:
    return list(
        HarnessMessage.objects.filter(session_id=session_id).order_by("position")
    )


async def test_a_started_subtask_becomes_a_busy_child_session(setup) -> None:
    forwarded = await setup.start(
        description="Find the bug",
        agent="Explorer",
        parent_tool_use_id="call-1",
    )

    child = await HarnessSession.objects.aget(parent_id=setup.session.id)
    assert forwarded == {
        "type": "subtask_started",
        "subtask_id": "t1",
        "description": "Find the bug",
        "agent": "explore",
        "parent_tool_use_id": "call-1",
        "child_session_id": str(child.id),
    }
    assert (child.title, child.agent_name, child.mode, child.status) == (
        "Find the bug",
        "explore",
        "plan",
        "busy",
    )
    assert (child.model, child.reasoning_effort, child.harness_id) == (
        "opus",
        "medium",
        "claude",
    )
    assert child.skill_ids == ["skill-1"]
    assert child.created_by_id == setup.session.created_by_id
    assert (child.workspace_id, child.organization_id) == (
        setup.session.workspace_id,
        setup.session.organization_id,
    )
    user, assistant = await sync_to_async(_messages)(child.id)
    assert (user.role, user.content, user.engine_meta) == ("user", "Find the bug", {})
    assert user.skill_ids == ["skill-1"]
    assert (assistant.role, assistant.content, assistant.model) == (
        "assistant",
        "",
        "opus",
    )
    assert (assistant.provider, assistant.harness_id) == ("claude", "claude")

    context = setup.registry.get_context(str(child.id))
    assert context["message_id"] == str(assistant.id)
    assert context["user_message_id"] == str(user.id)
    assert context["external_projection"] is True
    assert context["external_parent_session_id"] == str(setup.session.id)
    assert context["external_parent_message_id"] == str(setup.assistant.id)
    entry = setup.children()["t1"]
    assert (entry["parent_call_id"], entry["agent"], entry["subtask_id"]) == (
        "call-1",
        "explore",
        "t1",
    )
    assert entry["session"].id == child.id
    assert entry["assistant"].id == assistant.id


@pytest.mark.parametrize(
    ("agent", "expected"),
    [
        ("explore", "explore"),
        (" EXPLORER ", "explore"),
        ("plan", "general"),
        (None, "general"),
    ],
)
async def test_subagent_kinds_map_to_explore_or_general(setup, agent, expected) -> None:
    forwarded = await setup.start(agent=agent)

    child = await HarnessSession.objects.aget(parent_id=setup.session.id)
    assert forwarded["agent"] == expected
    assert child.agent_name == expected
    # Without a description the agent names the child.
    assert child.title == expected


async def test_the_child_takes_the_events_model_effort_and_bounded_title(setup) -> None:
    await setup.start(description="d" * 300, model="haiku", reasoning_effort="low")

    child = await HarnessSession.objects.aget(parent_id=setup.session.id)
    assert (child.model, child.reasoning_effort) == ("haiku", "low")
    assert child.title == "d" * 255


async def test_model_and_effort_fall_back_without_session_values(setup) -> None:
    await HarnessSession.objects.filter(id=setup.session.id).aupdate(
        model="", reasoning_effort=""
    )
    await setup.session.arefresh_from_db()

    await setup.start(description="x")

    child = await HarnessSession.objects.aget(parent_id=setup.session.id)
    assert (child.model, child.reasoning_effort) == ("sonnet", "high")


@pytest.mark.parametrize(
    ("prompt", "content", "available"),
    [
        ("Read every file", "Read every file", True),
        (
            None,
            "The agent did not provide readable task instructions for this subagent.",
            False,
        ),
        (
            "   ",
            "The agent did not provide readable task instructions for this subagent.",
            False,
        ),
        (
            7,
            "The agent did not provide readable task instructions for this subagent.",
            False,
        ),
    ],
)
async def test_delegated_prompts_are_the_childs_task(
    setup, prompt, content, available
) -> None:
    await setup.start(description="Short", prompt=prompt, agent_path="root/explore")

    child = await HarnessSession.objects.aget(parent_id=setup.session.id)
    user = (await sync_to_async(_messages)(child.id))[0]
    assert user.content == content
    assert user.engine_meta == {
        "delegation": {"prompt_available": available, "agent_path": "root/explore"}
    }


async def test_a_completed_child_keeps_its_streamed_text(setup) -> None:
    await setup.start(description="Task")
    entry = setup.children()["t1"]
    await sync_to_async(HarnessMessageRepository.append_content)(
        entry["assistant"], "streamed"
    )

    forwarded = await setup.finish(subtask_id="t1", status="completed", summary="sum")

    assistant = await HarnessMessage.objects.aget(id=entry["assistant"].id)
    child = await HarnessSession.objects.aget(id=entry["session"].id)
    assert forwarded["child_session_id"] == str(child.id)
    assert (assistant.content, assistant.finish, assistant.error) == (
        "streamed",
        "stop",
        "",
    )
    assert assistant.completed_at is not None
    assert child.status == "idle"
    assert setup.timeline.calls == [("settle", assistant.id)]
    assert entry["finished"] is True
    assert setup.dropped == [str(child.id)]


async def test_a_completed_child_without_text_gets_the_summary(setup) -> None:
    await setup.start(description="Task", parent_tool_use_id="call-9")
    entry = setup.children()["t1"]

    # Found by the parent tool call when the task id differs.
    await setup.finish(subtask_id="other", parent_tool_use_id="call-9", summary="Done")

    assistant = await HarnessMessage.objects.aget(id=entry["assistant"].id)
    assert (assistant.content, assistant.finish) == ("Done", "stop")
    assert setup.timeline.calls == [
        ("tail", entry["session"].id, assistant.id, "Done"),
        ("settle", assistant.id),
    ]


@pytest.mark.parametrize(
    ("status", "finish"), [("aborted", "aborted"), ("failed", "error")]
)
async def test_an_unsuccessful_child_fails_its_open_parts(
    setup, status, finish
) -> None:
    await setup.start(description="Task")
    entry = setup.children()["t1"]

    await setup.finish(subtask_id="t1", status=status)

    assistant = await HarnessMessage.objects.aget(id=entry["assistant"].id)
    assert (assistant.finish, assistant.error) == (finish, "Subagent ended")
    assert setup.timeline.calls == [
        ("fail", assistant.id, "error", "Subagent ended", entry["session"])
    ]
    child = await HarnessSession.objects.aget(id=entry["session"].id)
    assert child.status == "idle"


async def test_a_finish_for_an_unknown_child_is_forwarded_unchanged(setup) -> None:
    event = await setup.finish(subtask_id="nope", parent_tool_use_id="nope")

    assert event == {
        "type": "subtask_finished",
        "subtask_id": "nope",
        "parent_tool_use_id": "nope",
    }
    assert setup.timeline.calls == []
    assert setup.dropped == []


async def test_child_events_reach_the_child_of_their_tool_call(setup) -> None:
    await setup.start(description="Task", parent_tool_use_id="call-1")
    entry = setup.children()["t1"]
    root_key = str(setup.session.id)

    await setup.projection.on_child_event(root_key, "call-1", {"type": "text"})
    await setup.projection.on_child_event(root_key, "call-2", {"type": "lost"})
    await setup.projection.on_child_event(str(uuid.uuid4()), "call-1", {"type": "x"})

    session, assistant, event = setup.forwarded[-1]
    assert (session, assistant, event) == (
        entry["session"],
        entry["assistant"],
        {"type": "text"},
    )
    assert len(setup.forwarded) == 2


async def test_finalize_closes_open_children_as_errors(setup) -> None:
    await setup.start(subtask_id="t1", description="One")
    await setup.start(subtask_id="t2", description="Two")
    await setup.finish(subtask_id="t2")
    first = setup.children()["t1"]

    await setup.projection.finalize_children(setup.session)

    assistant = await HarnessMessage.objects.aget(id=first["assistant"].id)
    assert (assistant.finish, assistant.error) == ("error", "Parent external run ended")
    assert setup.dropped == [
        str(setup.children()["t2"]["session"].id),
        str(first["session"].id),
    ]


async def test_finalize_after_a_user_stop_aborts_and_survives_broken_children(
    setup,
) -> None:
    await setup.start(subtask_id="t1", description="One")
    await setup.start(subtask_id="t2", description="Two")
    broken, healthy = setup.children()["t1"], setup.children()["t2"]
    setup.timeline.failing.add(broken["assistant"].id)
    setup.user_abort = True

    with capture_logs() as logs:
        await setup.projection.finalize_children(setup.session)

    assistant = await HarnessMessage.objects.aget(id=healthy["assistant"].id)
    assert (assistant.finish, assistant.error) == (
        "aborted",
        "Parent external run ended",
    )
    assert setup.dropped == [str(healthy["session"].id)]
    assert [(log["event"], log["child_session_id"]) for log in logs] == [
        ("external_child_projection_finalize_failed", str(broken["session"].id))
    ]
