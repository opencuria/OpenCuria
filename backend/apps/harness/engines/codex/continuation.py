"""What the model is told when work goes on that was interrupted.

When another worker goes on with a turn, Codex tells its model that the user
interrupted the turn and that open calls were aborted. A note says what really
happened. The chat never shows it.

A new thread is told of the chat so far in its first message. One that is too long
for that keeps what was said, and its latest calls as far as they fit.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import datetime

from apps.harness.compaction import TOOL_OUTPUT_MAX_CHARS
from apps.harness.media.limits import MAX_CLAUDE_TOOL_ARGUMENT_BYTES
from apps.harness.providers.base import LLMMessage

from .activity import EndedAction, TurnActivity
from .carry import PutOffCall
from .session_store import OpenCalls

#: How the note is named in the model's context.
NOTE_NAME = "opencuria_continuation"

#: Characters the entries of a list share for what was called, so that every call can
#: be told from the others, and for the arguments or results.
_NAMES = 32_000
_DETAILS = 8_000
#: How many entries a list has. Shares of more would tell nothing.
_MAX_ENTRIES = 500

_INTRODUCTION = """\
OpenCuria moved this conversation to another process at {time} and had to \
interrupt your turn for that. The user did not interrupt anything and does not \
know about it, so do not mention it. The task and all instructions still apply. \
Go on exactly where you stopped, without a summary or a greeting, and do not \
repeat text or work that is done."""

_PUT_OFF = """\
These calls were not carried out yet. Make them again now, with exactly the same \
arguments, unless a new message of the user makes them pointless:"""

_CARRIED_OUT = """\
These calls were carried out completely, even if your history shows them, or the \
script that made them, as aborted or cancelled. Do not make them again:"""

_UNNAMED = """\
- {count} before these, for which there is no room here. Find out what they did \
before you repeat anything."""

_COMMANDS = """\
These commands, which you had left running, have ended, and their sessions are \
gone:"""

_AGENTS = """\
These subagents have ended. You may not have received their answers:"""

_NOT_CARRIED_OUT = """\
Every other call that you made in this turn and that your history shows as aborted \
or cancelled was not carried out and had no effect."""

_NOT_CARRIED_OUT_SINCE = """\
Every other call that you made since the last note like this one and that your \
history shows as aborted or cancelled was not carried out and had no effect. What \
the earlier notes say about the calls before them still holds: do not repeat what \
they list as carried out, even if this note does not list it."""

_SCRIPTS = """\
Scripts you had running were stopped. Of the calls they made, only those listed \
above as carried out or ended had an effect; do the rest in a new script."""

#: Characters the chat may take. Codex refuses a message of more than a million, and
#: the context of many models holds even fewer.
_CHAT = 300_000
#: How many of them what was said may take.
_SAID = 200_000

SHORTENED = """\
This conversation is too long to be repeated in full. Long texts are cut where it \
says [cut], and earlier tool calls are left out."""

#: Follows a turn that broke off, whose thread is not used again.
BROKE_OFF = """\
Your last turn broke off, and the conversation shows only what was recorded of it. \
Every call whose result is empty or incomplete may have been carried out completely, \
partly or not at all, and there may have been calls that are missing here. Commands \
and subagents that still ran were stopped. Look at what the workspace is like now \
before you repeat any of it or rely on it."""


def continuation_note(
    now: datetime,
    activity: TurnActivity,
    found: OpenCalls,
    put_off: Sequence[PutOffCall],
    *,
    moved_before: bool,
) -> str:
    """Return what the model needs to know to go on with its turn.

    *found* is what the thread's record had open when the turn came to rest. A turn
    that *moved_before* has notes of earlier workers in its history. This one only
    knows what happened since the last of them.
    """
    current, carried_out = activity.rounds, set(found.carried_out)
    left_running = [x for x in activity.ended_actions if x.began < x.ended]
    done = [
        action
        for action in activity.ended_actions
        if action not in left_running
        and (action.ended == current or action.id in carried_out)
    ]
    parts = [
        # The time also keeps Codex from dropping a note that repeats another.
        _INTRODUCTION.format(time=now.isoformat()),
        _section(
            _PUT_OFF,
            [
                (call.tool, json.dumps(call.arguments, ensure_ascii=False))
                for call in put_off
            ],
        ),
        _section(_CARRIED_OUT, [_outcome(action) for action in done]),
        _section(_COMMANDS, [_outcome(action) for action in left_running]),
        _section(
            _AGENTS,
            [
                (f"{agent.name} (thread {agent.thread})", agent.answer)
                for agent in activity.ended_agents
                # An answer reaches the model with the request after the next.
                if agent.ended >= current - 1
            ],
        ),
        _NOT_CARRIED_OUT_SINCE if moved_before else _NOT_CARRIED_OUT,
        _SCRIPTS if found.scripts else "",
    ]
    return "\n\n".join(part for part in parts if part)


def _outcome(action: EndedAction) -> tuple[str, str]:
    return (
        action.title,
        ("failed: " if action.failed else "succeeded: ") + action.result,
    )


def _section(heading: str, entries: list[tuple[str, str]]) -> str:
    """Return *heading* and a list of what and details, or nothing for no entries."""
    if not entries:
        return ""
    latest = entries[-_MAX_ENTRIES:]
    names = _shorten([what for what, _ in latest], _NAMES)
    details = _shorten([more for _, more in latest], _DETAILS)
    lines = [f"- {what}\n  {more}" for what, more in zip(names, details, strict=True)]
    if len(latest) < len(entries):
        lines.insert(0, _UNNAMED.format(count=len(entries) - len(latest)))
    return "\n".join([heading, *lines])


def _shorten(texts: list[str], total: int) -> list[str]:
    """Cut the longest of *texts* until all of them share *total* characters."""
    limit = left = total
    for position, length in enumerate(sorted(map(len, texts))):
        limit = left // (len(texts) - position)
        if length > limit:
            break
        left -= length
    return [_clip(text, limit) for text in texts]


def _clip(text: str, limit: int) -> str:
    """Cut *text* in its middle: what tells calls apart is often at their end."""
    if len(text) <= limit:
        return text
    tail = limit // 3
    return f"{text[: limit - tail]} [cut] {text[len(text) - tail :]}"


def told(history: Sequence[LLMMessage], *, broke_off: bool) -> list[LLMMessage]:
    """Return *history* as a new thread is told of it, within what Codex takes.

    *broke_off* says that nobody saw how the last turn ended.
    """
    messages = list(history)
    if sum(map(_size, messages)) > _CHAT:
        messages = [_note(SHORTENED), *_shortened(messages)]
    return [*messages, _note(BROKE_OFF)] if broke_off else messages


def _note(text: str) -> LLMMessage:
    return LLMMessage(role="system", content=text)


def _shortened(history: list[LLMMessage]) -> list[LLMMessage]:
    """Cut long texts and leave out the earlier calls together with their results."""
    said = [text for x in history if x.role != "tool" for text in _texts(x)]
    words = _shorten(said, _SAID)
    remaining = iter(words)
    messages = [
        _with_texts(
            message,
            iter(_shorten(_texts(message), TOOL_OUTPUT_MAX_CHARS))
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
