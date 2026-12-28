"""What a session is told of its chat, however long the chat is."""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.harness.engines.shared.retelling import (
    BROKE_OFF,
    SHORTENED,
    UNANSWERED,
    recall,
    retell,
)
from apps.harness.media.context import build_user_content
from apps.harness.providers.base import LLMMessage
from tests.apps.harness.support.fakes import FakeAccessor

#: What Codex takes in one message.
CODEX_LIMIT = 1_048_576


def _user(text: str, skill: str = "") -> LLMMessage:
    return LLMMessage(role="user", content=text, skill_context=skill)


def _call(
    key: str, result: str | list[dict[str, Any]], said: str = "", **arguments: str
) -> list[LLMMessage]:
    """Return a call, what the model said before it, and its result."""
    call = {"id": key, "name": "bash", "arguments": json.dumps(arguments)}
    return [
        LLMMessage(role="assistant", content=said or None, tool_calls=[call]),
        LLMMessage(role="tool", content=result, tool_call_id=key),
    ]


def _called(messages: list[LLMMessage]) -> list[str]:
    return [call["id"] for message in messages for call in message.tool_calls]


def _answered(messages: list[LLMMessage]) -> list[str | None]:
    return [x.tool_call_id for x in messages if x.role == "tool"]


async def _length(messages: list[LLMMessage]) -> int:
    content = await build_user_content(
        _user("Go on."), accessor=FakeAccessor(), history=messages
    )
    assert isinstance(content, str)
    return len(content)


def test_a_chat_that_fits_is_told_as_it_is():
    chat = [_user("Hello.", "A skill"), *_call("a", "x" * 60_000, command="ls")]
    assert retell([], broke_off=False) == []
    assert retell(chat, broke_off=False) == chat
    assert retell(chat, broke_off=True) == [
        *chat,
        LLMMessage(role="system", content=BROKE_OFF),
    ]


def test_a_session_whose_turn_broke_off_hears_the_message_it_may_have_missed():
    """Its program may have ended before it wrote the message down."""
    chat = [_user("Hello."), *_call("a", "x"), _user("Go on.", "s" * 400_000)]
    chat += _call("b", "")
    shortened, asked, note = recall(chat)
    assert shortened.content == SHORTENED
    assert (asked.role, asked.content) == ("user", "Go on.")
    assert "[cut]" in asked.skill_context
    assert note.content == f"{BROKE_OFF} {UNANSWERED}"
    assert [message.content for message in recall([])] == [BROKE_OFF]


async def test_a_long_chat_keeps_its_words_and_its_latest_calls():
    """A call and its result stay or go together."""
    chat = [_user("The task."), *_call("call_0", "", "First I look.")]
    for number in range(1, 400):
        chat += _call(f"call_{number}", "x" * 50_000, command="y" * 500)
    chat += [LLMMessage(role="assistant", content="So far."), *_call("open", "")]

    first, task, look, *kept, last = retell(chat, broke_off=True)
    assert (first.content, last.content) == (SHORTENED, BROKE_OFF)
    assert (task, look.content, look.tool_calls) == (chat[0], "First I look.", [])
    calls = _called(kept)
    assert calls == _answered(kept)
    assert calls == [*(f"call_{n}" for n in range(401 - len(calls), 400)), "open"]
    assert 50 < len(calls) < 200
    results = [str(message.content) for message in kept if message.role == "tool"]
    assert ["[cut]" in result for result in results] == [True] * len(calls[1:]) + [
        False
    ]
    assert "So far." in [message.content for message in kept]
    assert 250_000 < await _length(retell(chat, broke_off=True)) < CODEX_LIMIT / 2


@pytest.mark.parametrize(
    "chat",
    [
        [_user("x" * 3_000_000)],
        [_user("Do it.", "skill " * 10_000)] * 40,
        [x for n in range(30) for x in _call(f"call_{n}", "", content="z" * 70_000)],
        [_user(f"Message {n} " + "w" * 1_000) for n in range(3_000)],
        [x for n in range(9_000) for x in _call(f"call_{n}", "")],
    ],
    ids=["message", "skills", "arguments", "messages", "calls"],
)
async def test_no_chat_is_too_long_for_codex(chat: list[LLMMessage]):
    messages = retell(chat, broke_off=False)
    assert messages[0].content == SHORTENED
    assert await _length(messages) < CODEX_LIMIT
    assert len(messages) > 1


def test_long_texts_are_cut_before_short_ones():
    """What the user said is told in full beside a skill or a text that is long."""
    asked = "Fix the bug, but leave the tests alone."
    chat = [_user(asked, "s" * 200_000), _user("t" * 200_000)]
    _, first, second = retell(chat, broke_off=False)
    assert first.content == asked
    assert "[cut]" in first.skill_context
    assert "[cut]" in str(second.content)


def test_the_pictures_of_a_long_chat_stay_with_their_results():
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    result = [{"type": "text", "text": "r" * 400_000}, image]
    chat = [_user("Look."), *_call("shot", result)]
    *_, message = retell(chat, broke_off=False)
    assert isinstance(message.content, list)
    text, picture = message.content
    assert "[cut]" in text["text"]
    assert picture == image
