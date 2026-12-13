"""Tests for the Claude CLI's user input stream: prompt, steers and media reads."""

from __future__ import annotations

import base64
from dataclasses import replace
from typing import Any

import pytest

from apps.harness.engines.claude import prompt_input
from apps.harness.engines.claude.engine import ClaudeEngine
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.providers.base import LLMMessage
from apps.harness.tools import default_tool_registry
from tests.apps.harness.contracts.steering_fixtures import recording_channel
from tests.apps.harness.engines.claude.bridge_fixtures import bridge_case
from tests.apps.harness.support.fakes import TINY_PNG, MediaAccessor

IMAGE = "/workspace/shot.png"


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
    channel.end_feed()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_without_steering_only_the_prompt_is_sent() -> None:
    stream = _engine()._input_stream("Hello", None)
    assert (await anext(stream))["message"]["content"] == "Hello"
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_new_conversations_replay_history_and_resumed_ones_do_not() -> None:
    engine = _engine()
    assert engine._options is not None
    history = [LLMMessage(role="user", content="earlier question")]
    engine._options = replace(engine._options, history=history)
    fresh = await engine._prompt_with_history("next")
    assert "earlier question" in str(fresh)
    assert [m.content for m in engine._image_history] == ["earlier question", "next"]
    engine.external_session_id = "resumed"
    resumed = await engine._prompt_with_history("next")
    assert "earlier question" not in str(resumed)


async def test_attachments_in_prompts_and_steers_are_hydrated() -> None:
    engine = _engine()
    content = await engine._prompt_with_history(f"look @file:{IMAGE}")
    assert isinstance(content, list)
    assert base64.b64encode(TINY_PNG).decode() in str(content)
    steer = await engine._steer_content(f"and @file:{IMAGE}")
    assert isinstance(steer, list)
    assert [m.content for m in engine._image_history][-1] == f"and @file:{IMAGE}"


async def test_unhydratable_steers_still_reach_the_agent_as_text(monkeypatch) -> None:
    engine = _engine()

    async def broken(*args: object, **kwargs: object) -> object:
        raise OSError("runner unavailable")

    monkeypatch.setattr(prompt_input, "build_user_content", broken)
    assert await engine._steer_content("keep going") == "keep going"
    assert engine._image_history[-1].content == "keep going"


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
