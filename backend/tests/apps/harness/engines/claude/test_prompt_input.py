"""Tests for the Claude CLI's user input stream: prompt, steers and media reads."""

from __future__ import annotations

import asyncio
import base64
from dataclasses import replace
from typing import Any

import pytest

from apps.harness.contracts.handover import PauseLevel
from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.engines.claude import prompt_input
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tools import default_tool_registry
from apps.plugins.services.skill_documents import SkillPackage
from tests.apps.harness.contracts.steering_fixtures import recording_channel
from tests.apps.harness.engines.claude.bridge_fixtures import bridge_case, continued
from tests.apps.harness.support.fakes import TINY_PNG, MediaAccessor
from tests.apps.harness.support.helpers import TERSE, queued_message

IMAGE = "/workspace/shot.png"
REVIEW = MessageSkills(("s1",), (SkillPackage("---\nname: Review\n---\nRead all."),))


def _engine(rule: str = "allow", answer: str | None = None) -> ClaudeEngine:
    async def permission(**kwargs: Any) -> str:
        assert answer is not None
        return answer

    engine, _, _, _ = bridge_case(
        MediaAccessor({IMAGE: TINY_PNG}),
        evaluator=PermissionEvaluator(global_rules={"*": "allow", "read": rule}),
        on_permission=permission if answer is not None else None,
    )
    return engine


async def test_the_prompt_comes_first_then_steers_as_they_arrive() -> None:
    engine = _engine()
    channel, delivered = recording_channel()
    assert engine._options is not None
    engine._options = replace(engine._options, steering=channel)
    channel.submit("also check the tests")
    stream = engine._input_stream("Fix the bug", channel)
    first = await anext(stream)
    assert first == {
        "type": "user",
        "message": {"role": "user", "content": "Fix the bug"},
        "parent_tool_use_id": None,
        "session_id": "default",
        "origin": {"kind": "human"},
    }
    steer = await anext(stream)
    assert steer["priority"] == "next"
    assert steer["message"] == {"role": "user", "content": "also check the tests"}
    assert delivered == [["also check the tests"]]
    channel.submit("and the docs")
    assert (await anext(stream))["message"]["content"] == "and the docs"
    # The gate's release ends the feed; later steers wait for a follow-up run.
    engine._task_gate.release()
    channel.submit("after the run")
    with pytest.raises(StopAsyncIteration):
        await anext(stream)
    assert [entry.content for entry in channel.pending()] == ["after the run"]


async def test_nothing_is_said_before_the_chat_knows_its_session() -> None:
    engine = _engine()
    engine._bound.clear()
    prompt = asyncio.ensure_future(anext(engine._input_stream("Hello", None)))
    await asyncio.sleep(0.01)
    assert not prompt.done()
    engine._bound.set()
    assert (await prompt)["message"]["content"] == "Hello"


async def test_steers_reach_the_cli_while_a_background_task_runs() -> None:
    engine = _engine()
    channel, delivered = recording_channel()
    assert engine._options is not None
    engine._options = replace(engine._options, steering=channel)
    stream = engine._input_stream("Run the suite in the background", channel)
    await anext(stream)
    engine._task_gate.task_started("suite")
    engine._task_gate.turn_ended()
    channel.submit("how far is it?")
    steer = await anext(stream)
    assert steer["message"]["content"] == "how far is it?"
    assert delivered == [["how far is it?"]]
    engine._task_gate.close()


async def test_the_input_outlives_an_ended_feed_until_the_gate_releases() -> None:
    engine = _engine()
    channel, _delivered = recording_channel()
    stream = engine._input_stream("Hello", channel)
    await anext(stream)
    channel.end_feed()
    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.01)
    assert not pending.done()
    engine._task_gate.release()
    with pytest.raises(StopAsyncIteration):
        await pending


async def test_without_steering_the_prompt_waits_for_the_gate() -> None:
    engine = _engine()
    stream = engine._input_stream("Hello", None)
    assert (await anext(stream))["message"]["content"] == "Hello"
    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.01)
    assert not pending.done()
    engine._task_gate.turn_ended()
    with pytest.raises(StopAsyncIteration):
        await pending


async def test_new_conversations_replay_history_and_resumed_ones_do_not() -> None:
    engine = _engine()
    assert engine._options is not None
    history = [LLMMessage(role="user", content="earlier question")]
    engine._options = replace(engine._options, history=history)
    fresh = await engine._prompt_with_history("next")
    assert "earlier question" in str(fresh)
    assert [m.content for m in engine._image_history] == ["earlier question", "next"]
    engine.session.id = "resumed"
    resumed = await engine._prompt_with_history("next")
    assert "earlier question" not in str(resumed)


async def test_attachments_in_prompts_and_steers_are_hydrated() -> None:
    engine = _engine()
    content = await engine._prompt_with_history(f"look @file:{IMAGE}")
    assert isinstance(content, list)
    assert base64.b64encode(TINY_PNG).decode() in str(content)
    steer = await engine._steer_content(queued_message(f"and @file:{IMAGE}"))
    assert isinstance(steer, list)
    assert [m.content for m in engine._image_history][-1] == f"and @file:{IMAGE}"


async def test_unhydratable_steers_still_reach_the_agent_as_text(monkeypatch) -> None:
    engine = _engine()

    async def broken(*args: object, **kwargs: object) -> object:
        raise OSError("runner unavailable")

    monkeypatch.setattr(prompt_input, "build_user_content", broken)
    assert await engine._steer_content(queued_message("keep going")) == "keep going"
    assert engine._image_history[-1].content == "keep going"
    with_skill = await engine._steer_content(queued_message("keep going", REVIEW))
    assert with_skill == f"{REVIEW.context}keep going"


async def test_skills_precede_only_the_message_they_were_selected_for() -> None:
    engine = _engine()
    channel, _delivered = recording_channel()
    assert engine._options is not None
    engine._options = replace(engine._options, steering=channel, message_skills=REVIEW)
    stream = engine._input_stream("Check the diff", channel)
    channel.submit("and the tests")
    channel.submit("now the docs", skills=TERSE)

    contents = [(await anext(stream))["message"]["content"] for _ in range(3)]

    assert contents == [
        f"{REVIEW.context}Check the diff",
        "and the tests",
        f"{TERSE.context}now the docs",
    ]
    engine._task_gate.release()


async def test_files_named_by_a_skill_are_never_attached() -> None:
    engine = _engine()
    skills = MessageSkills(("s1",), (SkillPackage(f"See @file:{IMAGE}"),))
    assert engine._options is not None
    engine._options = replace(engine._options, message_skills=skills)
    content = await engine._prompt_with_history("go")
    assert content == f"{skills.context}go"


@pytest.mark.parametrize(
    ("rule", "answer", "expected"),
    [
        ("allow", None, True),
        ("deny", "once", False),
        ("ask", None, False),
        ("ask", "once", True),
        ("ask", "always", True),
        ("ask", "reject", False),
    ],
)
async def test_media_reads_follow_the_native_read_policy(
    rule, answer, expected
) -> None:
    assert await _engine(rule, answer)._authorize_media_read(IMAGE) is expected


async def test_media_reads_need_a_running_turn() -> None:
    engine = ClaudeEngine(tools=default_tool_registry(), accessor=MediaAccessor())
    assert await engine._authorize_media_read(IMAGE) is False
    without_bridge = _engine()
    without_bridge._bridge = None
    assert await without_bridge._authorize_media_read(IMAGE) is False


async def test_an_explicit_read_authorizer_wins() -> None:
    engine = _engine("deny")
    assert engine._options is not None
    asked: list[str] = []

    async def authorize(path: str) -> bool:
        asked.append(path)
        return True

    engine._options = replace(engine._options, authorize_file_read=authorize)
    content = await engine._prompt_with_history(f"look @file:{IMAGE}")
    assert asked == [IMAGE]
    assert isinstance(content, list)


async def test_a_turn_that_goes_on_only_gets_what_the_cli_had_not_read() -> None:
    engine = _engine()
    left = queued_message("and be quick", TERSE)
    continued(engine, arrived=[left])
    channel, delivered = recording_channel()
    stream = engine._input_stream("", channel)
    steer = await anext(stream)
    assert steer["message"]["content"] == f"{TERSE.context}and be quick"
    assert steer["priority"] == "next"
    assert steer["uuid"] == engine._sent_messages[0].uuid
    assert delivered == [], "the chat shows it already"
    channel.submit("one more")
    assert (await anext(stream))["message"]["content"] == "one more"
    assert [item.entry.content for item in engine._sent_messages] == [
        "and be quick",
        "one more",
    ]


async def test_a_steer_for_a_turn_that_leaves_is_kept_for_the_next_worker() -> None:
    """The CLI would begin a new turn with it and drop the deferred call."""
    engine = _engine()
    channel, delivered = recording_channel()
    assert engine._options is not None
    engine._options = replace(engine._options, steering=channel)
    engine._reset_run_state()
    engine._bound.set()
    stream = engine._input_stream("Hello", channel)
    await anext(stream)
    pause = engine._options.pause
    pause.begin()
    pause.request(PauseLevel.SAFE_POINT)
    pause.end()
    assert engine.safe_point.leaving, "nobody works in this test"
    channel.submit("too late")
    pending = asyncio.ensure_future(anext(stream))
    await asyncio.sleep(0.01)
    assert not pending.done()
    assert delivered == [["too late"]]
    assert [(item.entry.content, item.uuid) for item in engine._sent_messages] == [
        ("too late", "")
    ]
    engine._task_gate.release()
    with pytest.raises(StopAsyncIteration):
        await pending
