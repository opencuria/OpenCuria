"""Chat transcripts for MCP callers: state, pending input, messages and steps."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from django.utils import timezone

from apps.harness.execution import service as process_service
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.services import HarnessService
from apps.mcp_app import resolve
from apps.mcp_app.errors import ToolError
from apps.mcp_app.tools import chat_transcripts
from apps.mcp_app.tools.chat_transcripts import (
    TranscriptPage,
    chat_state,
    part_detail,
    pending_inputs,
    reply_since,
    transcript,
    wait_for_chat,
)
from tests.apps.mcp_app.conftest import World, _build_world

pytestmark = pytest.mark.django_db

#: A part spec: (type, state, fields of the part).
Part = tuple[str, str, dict[str, Any]]


@pytest.fixture
def world(db, monkeypatch) -> World:
    monkeypatch.setattr(process_service._process, "service", HarnessService())
    return _build_world()


def session_of(world: World, **fields: Any) -> HarnessSession:
    return HarnessSession.objects.create(
        workspace=world.workspace,
        organization_id=world.org.id,
        created_by=world.user,
        title=fields.pop("title", "Chat"),
        last_message_at=timezone.now(),
        **fields,
    )


def add_turn(
    session: HarnessSession, prompt: str, parts: list[Part], **reply: Any
) -> HarnessMessage:
    position = HarnessMessage.objects.filter(session=session).count()
    HarnessMessage.objects.create(
        session=session, role="user", content=prompt, position=position
    )
    message = HarnessMessage.objects.create(
        session=session,
        role="assistant",
        position=position + 1,
        completed_at=timezone.now(),
        **{"finish": "stop", **reply},
    )
    for index, (kind, state, fields) in enumerate(parts):
        HarnessPart.objects.create(
            message=message, type=kind, state=state, position=index, **fields
        )
    return message


def text(output: str) -> Part:
    return ("text", "completed", {"output": output})


def tool(title: str, name: str = "bash", state: str = "completed") -> Part:
    return ("tool", state, {"title": title, "display": {"tool": name}})


def read(
    world: World,
    session: HarnessSession,
    *,
    limit: int = 10,
    before: int | None = None,
    detail: str = "concise",
) -> dict[str, Any]:
    label = resolve.WorkspaceLabel(id=world.workspace.id, name=world.workspace.name)
    return transcript(
        world.ctx(), session, label, TranscriptPage(limit, before, detail)
    )


def last_reply(data: dict[str, Any]) -> dict[str, Any]:
    return data["messages"][-1]


# -- Steps of a turn ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "title", "label"),
    [
        ("bash", "Run tests", "bash: Run tests"),
        ("browser_click", "Playwright / browser_click", "Playwright / browser_click"),
        (
            "mcp__pw__Browser_Click",
            "Playwright / browser_click",
            "Playwright / browser_click",
        ),
        ("bash", "  Run / Run /  tests ", "bash: Run / tests"),
        ("bash", "", "bash"),
    ],
)
def test_tool_steps_are_named_once(world, name, title, label):
    session = session_of(world)
    add_turn(session, "go", [tool(title, name), text("done")])
    assert last_reply(read(world, session))["activity"] == [label]


def test_patches_subagents_and_compactions_are_steps(world):
    session = session_of(world)
    add_turn(
        session,
        "go",
        [
            (
                "patch",
                "completed",
                {"display": {"path": "a.py", "additions": 3, "deletions": 1}},
            ),
            (
                "subtask",
                "running",
                {"display": {"agent": "explore", "summary": "Find", "status": "error"}},
            ),
            ("compaction", "completed", {}),
            ("reasoning", "completed", {"display": {"summary": "plan"}}),
            ("step-start", "completed", {}),
            tool("Long", state="error"),
        ],
    )
    assert last_reply(read(world, session))["activity"] == [
        "edited a.py (+3 -1)",
        "subagent explore: Find [error]",
        "conversation context was compacted",
        "bash: Long [error]",
    ]


def test_repeated_steps_fold_and_long_turns_keep_the_latest(world):
    session = session_of(world)
    add_turn(
        session,
        "go",
        [tool("Same")] * 3 + [tool(f"Step {number}") for number in range(20)],
    )
    reply = last_reply(read(world, session))
    assert reply["earlier_steps_omitted"] == 6
    assert len(reply["activity"]) == 15
    assert reply["activity"][-1] == "bash: Step 19"
    full = last_reply(read(world, session, detail="full"))
    assert full["activity"][0]["summary"] == "bash: Same"
    assert "earlier_steps_omitted" not in full
    folded = session_of(world)
    add_turn(folded, "go", [tool("Same")] * 3)
    assert last_reply(read(world, folded))["activity"] == ["bash: Same (\u00d73)"]


def test_full_detail_names_part_ids_reasoning_and_the_model(world):
    session = session_of(world)
    add_turn(
        session,
        "go",
        [("reasoning", "completed", {"display": {"summary": "plan"}}), text("ok")],
        model="claude-x",
    )
    reply = last_reply(read(world, session, detail="full"))
    (thinking,) = reply["activity"]
    assert (thinking["kind"], thinking["summary"]) == ("reasoning", "thinking: plan")
    assert uuid.UUID(str(thinking["part_id"]))
    assert reply["model"] == "claude-x"
    assert "model" not in last_reply(read(world, session))


def test_texts_steers_finish_reasons_and_errors(world):
    session = session_of(world)
    add_turn(
        session,
        "go",
        [
            text("first"),
            text("   "),
            ("steer", "completed", {"output": "also check b"}),
            text("second"),
        ],
        finish="length",
        error="Context window exceeded",
        retry_at=datetime(2030, 1, 2, 3, 4, 5, 678, tzinfo=UTC),
    )
    reply = last_reply(read(world, session))
    assert reply["text"] == "first\n\nsecond"
    assert reply["messages_sent_during_turn"] == ["also check b"]
    assert (reply["finish"], reply["error"]) == ("length", "Context window exceeded")
    assert reply["retry_at"] == "2030-01-02T03:04:05+00:00"
    normal = session_of(world)
    add_turn(normal, "go", [], finish="end_turn")
    assert not {"finish", "error", "retry_at"} & set(last_reply(read(world, normal)))


# -- Paging, state and replies --------------------------------------------


def test_pages_count_back_from_the_end(world):
    session = session_of(world, model="gpt-x", cost=0.123456)
    for turn in range(3):
        add_turn(session, f"q{turn}", [text(f"a{turn}")])
    page = read(world, session, limit=2)
    assert [message["index"] for message in page["messages"]] == [4, 5]
    assert (page["total_messages"], page["older_messages"], page["next_before"]) == (
        6,
        4,
        4,
    )
    assert page["chat"]["model"] == "gpt-x"
    assert page["chat"]["cost_usd"] == 0.1235
    older = read(world, session, limit=3, before=2)
    assert [message["index"] for message in older["messages"]] == [0, 1]
    assert "next_before" not in older
    assert read(world, session, limit=3, before=99)["messages"][-1]["index"] == 5


def test_pending_questions_put_the_chat_in_waiting_state(world):
    session = session_of(world, status="busy")
    add_turn(session, "go", [tool("Ask")])
    assert chat_state(session, []) == "running"
    QuestionRequest.objects.create(
        organization_id=world.org.id,
        workspace_id=world.workspace.id,
        session_id=session.id,
        status="pending",
        questions=[
            {"question": "Which?", "options": [{"label": "A"}, "B"], "multiple": True},
            "malformed",
        ],
    )
    (pending,) = pending_inputs(session)
    assert pending["type"] == "question"
    assert pending["questions"] == [
        {"question": "Which?", "options": ["A", "B"], "multiple": True}
    ]
    assert "subagent_chat_id" not in pending
    page = read(world, session)
    assert page["state"] == "waiting_for_input"
    assert page["waiting_for_input"] == [pending]


def test_replies_since_an_index_or_the_last_answer(world):
    session = session_of(world)
    add_turn(session, "q0", [text("a0")])
    add_turn(session, "q1", [text("a1")])
    since = reply_since(session.id, 2)
    assert [reply["text"] for reply in since["reply"]] == ["a1"]
    assert since["state"] == "idle"
    assert "next_step" not in since
    later = reply_since(session.id, 10)
    assert [reply["index"] for reply in later["reply"]] == [3]
    HarnessSession.objects.filter(id=session.id).update(status="busy")
    assert "chat_read with wait_seconds" in reply_since(session.id, 0)["next_step"]


def test_long_chats_are_read_only_as_far_back_as_needed(world):
    session = session_of(world)
    for index in range(8):
        add_turn(session, f"q{index}", [text(f"a{index}")])
    loaded: list[int] = []
    timeline = chat_transcripts.timeline_to_out

    def counting(*args: Any) -> dict[str, Any]:
        result = timeline(*args)
        loaded.append(len(result["messages"]))
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(chat_transcripts, "timeline_to_out", counting)
        page = read(world, session, limit=2)
        assert [row["index"] for row in page["messages"]] == [14, 15]
        assert (page["total_messages"], page["next_before"]) == (16, 14)
        reply = reply_since(session.id, 14)["reply"]
        assert [(row["index"], row["text"]) for row in reply] == [(15, "a7")]
        # Only prompts since the last answer: look further back for it.
        for position in range(16, 28):
            HarnessMessage.objects.create(
                session=session, role="user", content="steer", position=position
            )
        assert [r["index"] for r in reply_since(session.id, 28)["reply"]] == [15]
    assert loaded == [2, 10, 10, 28]


def test_a_chat_without_answers_replies_with_nothing(world):
    session = session_of(world)
    HarnessMessage.objects.create(
        session=session, role="user", content="hi", position=0
    )
    assert reply_since(session.id, 0)["reply"] == []


class _Clock:
    """Monotonic clock that advances one second per reading."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        self.now += 1.0
        return self.now


def _poll_states(monkeypatch, states: list[str]) -> list[str]:
    """Answer each busy check with the next state; return the states read."""
    remaining = iter(states)
    seen: list[str] = []

    def state(_session, _pending) -> str:
        seen.append(next(remaining))
        return seen[-1]

    monkeypatch.setattr(chat_transcripts, "chat_state", state)
    monkeypatch.setattr(
        chat_transcripts.ConversationService, "get_session", lambda _self, _id: None
    )
    monkeypatch.setattr(chat_transcripts, "pending_inputs", lambda _session: [])
    monkeypatch.setattr(chat_transcripts, "_POLL_SECONDS", 0)
    monkeypatch.setattr(
        chat_transcripts, "time", SimpleNamespace(monotonic=_Clock().monotonic)
    )
    return seen


async def test_waiting_zero_seconds_returns_at_once_without_reading_the_chat(
    monkeypatch,
):
    seen = _poll_states(monkeypatch, [])
    await asyncio.wait_for(wait_for_chat(uuid.uuid4(), 0), 5)
    assert seen == []


async def test_waiting_polls_a_running_chat_until_the_deadline(monkeypatch):
    seen = _poll_states(monkeypatch, ["running"] * 10)
    # The deadline is the first reading (1) + 3 s; readings 2 and 3 poll again.
    await asyncio.wait_for(wait_for_chat(uuid.uuid4(), 3), 5)
    assert seen == ["running"] * 3


async def test_a_server_that_ends_answers_with_the_chat_still_running(monkeypatch):
    monkeypatch.setattr(chat_transcripts, "server_end", SimpleNamespace(has_begun=True))
    seen = _poll_states(monkeypatch, ["running"] * 2)
    await asyncio.wait_for(wait_for_chat(uuid.uuid4(), 60), 5)
    assert seen == ["running"]


@pytest.mark.parametrize("settled", ["idle", "waiting_for_input"])
async def test_waiting_returns_once_the_chat_settles(monkeypatch, settled):
    seen = _poll_states(monkeypatch, ["running", "running", settled])
    await asyncio.wait_for(wait_for_chat(uuid.uuid4(), 60), 5)
    assert seen == ["running", "running", settled]


# -- Step details ---------------------------------------------------------


def test_step_details_show_input_and_output(world):
    session = session_of(world)
    message = add_turn(session, "go", [])
    part = HarnessPart.objects.create(
        message=message,
        type="tool",
        state="completed",
        title="Run tests",
        input={"command": "pytest"},
        output="42 passed",
        display={"tool": "bash"},
        position=0,
    )
    detail = part_detail(session, str(part.id))["part"]
    assert detail == {
        "part_id": str(part.id),
        "kind": "tool",
        "tool": "bash",
        "title": "Run tests",
        "state": "completed",
        "input": '{"command": "pytest"}',
        "output": "42 passed",
    }


def test_step_details_refuse_foreign_or_malformed_ids(world):
    session, other = session_of(world), session_of(world, title="Other")
    message = add_turn(other, "go", [])
    part = HarnessPart.objects.create(
        message=message, type="text", state="completed", position=0
    )
    with pytest.raises(ToolError, match="part_id must be a UUID"):
        part_detail(session, "step-1")
    with pytest.raises(ToolError, match=f"does not belong to chat {session.id}"):
        part_detail(session, str(part.id))
