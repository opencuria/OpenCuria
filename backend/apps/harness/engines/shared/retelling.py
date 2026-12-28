"""What the program of a chat is told when it does not know all of it.

A new session is told of the chat so far in its first message. One that is too long
for that keeps what was said, and its latest calls as far as they fit. A session
whose last turn broke off knows the chat, but not how far that turn came.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import replace

from apps.harness.compaction import TOOL_OUTPUT_MAX_CHARS
from apps.harness.media.limits import MAX_CLAUDE_TOOL_ARGUMENT_BYTES
from apps.harness.providers.base import LLMMessage

#: Characters the chat may take. Codex refuses a message of more than a million, and
#: the context of many models holds even fewer.
_CHAT = 300_000
#: How many of them what was said may take.
_SAID = 200_000

SHORTENED = """\
This conversation is too long to be repeated in full. Long texts are cut where it \
says [cut], and earlier tool calls are left out."""

#: Follows a turn whose end nobody saw.
BROKE_OFF = """\
Your last turn broke off, and the conversation shows only what was recorded of it. \
Every call whose result is empty or incomplete may have been carried out completely, \
partly or not at all, and there may have been calls that are missing here. Commands \
and subagents that still ran were stopped. Look at what the workspace is like now \
before you repeat any of it or rely on it."""

#: Goes on with it for a session that is still there: its program may have ended
#: before it wrote down the message.
UNANSWERED = """\
The message above is the one it answered, in case you never received it."""


def retell(history: Sequence[LLMMessage], *, broke_off: bool) -> list[LLMMessage]:
    """Return *history* as a new session hears of it, within what a message takes.

    *broke_off* says that nobody saw how the last turn ended.
    """
    messages = _fitting(list(history))
    return [*messages, _note(BROKE_OFF)] if broke_off else messages


def recall(history: Sequence[LLMMessage]) -> list[LLMMessage]:
    """Return what a session has to hear whose last turn broke off."""
    asked = next((item for item in reversed(history) if item.role == "user"), None)
    if asked is None:
        return [_note(BROKE_OFF)]
    return [*_fitting([asked]), _note(f"{BROKE_OFF} {UNANSWERED}")]


def shorten(texts: list[str], total: int) -> list[str]:
    """Cut the longest of *texts* until all of them share *total* characters."""
    limit = left = total
    for position, length in enumerate(sorted(map(len, texts))):
        limit = left // (len(texts) - position)
        if length > limit:
            break
        left -= length
    return [_clip(text, limit) for text in texts]


def _fitting(messages: list[LLMMessage]) -> list[LLMMessage]:
    if sum(map(_size, messages)) <= _CHAT:
        return messages
    return [_note(SHORTENED), *_shortened(messages)]


def _clip(text: str, limit: int) -> str:
    """Cut *text* in its middle: what tells calls apart is often at their end."""
    if len(text) <= limit:
        return text
    tail = limit // 3
    return f"{text[: limit - tail]} [cut] {text[len(text) - tail :]}"


def _note(text: str) -> LLMMessage:
    return LLMMessage(role="system", content=text)


def _shortened(history: list[LLMMessage]) -> list[LLMMessage]:
    """Cut long texts and leave out the earlier calls together with their results."""
    said = [text for x in history if x.role != "tool" for text in _texts(x)]
    words = shorten(said, _SAID)
    remaining = iter(words)
    messages = [
        _with_texts(
            message,
            iter(shorten(_texts(message), TOOL_OUTPUT_MAX_CHARS))
            if message.role == "tool"
            else remaining,
        )
        for message in history
    ]
    first = _first_call_that_fits(messages, _CHAT - sum(map(len, words)))
    return [
        message if index >= first else replace(message, tool_calls=[])
        for index, message in enumerate(messages)
        if index >= first or (message.role != "tool" and any(_texts(message)))
    ]


def _first_call_that_fits(messages: list[LLMMessage], room: int) -> int:
    """Return from which message on all calls have *room* with their results."""
    first = len(messages)
    for index in reversed(range(len(messages))):
        message = messages[index]
        room -= _size(message) if message.role == "tool" else _calls_size(message)
        if room < 0:
            break
        if message.role != "tool":
            first = index
    return first


def _size(message: LLMMessage) -> int:
    return sum(map(len, _texts(message))) + _calls_size(message)


def _calls_size(message: LLMMessage) -> int:
    """Return what the calls take; the arguments of each are bounded later."""
    return sum(
        min(len(str(call)), MAX_CLAUDE_TOOL_ARGUMENT_BYTES)
        for call in message.tool_calls or ()
    )


def _texts(message: LLMMessage) -> list[str]:
    """Return the texts of a message, without what its files hold."""
    content = message.content
    if isinstance(content, list):
        parts = [part["text"] for part in content if part.get("type") == "text"]
    else:
        parts = [content or ""]
    return [message.skill_context, *parts]


def _with_texts(message: LLMMessage, texts: Iterator[str]) -> LLMMessage:
    """Return *message* with the next of *texts* in place of its own."""
    skill_context, content = next(texts), message.content
    if isinstance(content, list):
        content = [
            {**part, "text": next(texts)} if part.get("type") == "text" else part
            for part in content
        ]
    else:
        content = next(texts)
    return replace(message, skill_context=skill_context, content=content)
