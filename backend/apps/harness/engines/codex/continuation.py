"""What the model is told when another worker goes on with its turn.

Codex tells its model that the user interrupted the turn and that open calls
were aborted. This note says what really happened. The chat never shows it.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime

from .activity import EndedAction, TurnActivity
from .carry import PutOffCall
from .session_store import OpenCalls

#: How the note is named in the model's context.
NOTE_NAME = "opencuria_continuation"

#: How many entries a list has; the latest count.
_MAX_ENTRIES = 32
#: Characters that the entries of a list share for arguments or results.
_SHARED_CHARACTERS = 8000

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

_NOT_CARRIED_OUT = """\
Every other call that your history shows as aborted or cancelled was not carried \
out and had no effect."""

_SCRIPTS = """\
Scripts you had running were stopped. Only the calls listed above were carried \
out; do the rest in a new script."""

_COMMANDS = """\
These commands, which you had left running, have ended, and their sessions are \
gone:"""

_AGENTS = """\
These subagents have ended. You may not have received their answers:"""


def continuation_note(
    now: datetime,
    activity: TurnActivity,
    found: OpenCalls,
    put_off: Sequence[PutOffCall],
) -> str:
    """Return what the model needs to know to go on with its turn.

    *found* is what the thread's record had open when the turn came to rest.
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
        _NOT_CARRIED_OUT,
        _SCRIPTS if found.scripts else "",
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
    share = _SHARED_CHARACTERS // len(latest)
    lines = [f"- {what}\n  {_clip(details, share)}" for what, details in latest]
    if len(latest) < len(entries):
        lines.insert(0, f"- {len(entries) - len(latest)} earlier ones")
    return "\n".join([heading, *lines])


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " [cut]"
