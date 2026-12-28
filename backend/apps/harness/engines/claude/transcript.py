"""Read from a stored transcript which tool call its CLI put off.

The CLI marks the call it deferred with an attachment. Resumed with that mark, it
carries the call out before anything else; the call's result settles it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from apps.harness.json_types import dict_items, is_object

_DEFERRED = "hook_deferred_tool"

Entry = Mapping[str, Any]


def json_line(entry: Entry) -> bytes:
    """Return the line of a restored transcript file that holds *entry*."""
    return json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


def _blocks(entry: Entry, kind: str) -> list[dict[str, Any]]:
    """Return the message blocks of one *kind*; none for other entries."""
    message = entry.get("message")
    content = message.get("content") if is_object(message) else None
    return [block for block in dict_items(content) if block.get("type") == kind]


def _deferred_call(entry: Entry) -> str:
    """Return the call that *entry* marks as deferred ("" for other entries)."""
    attachment = entry.get("attachment")
    if not is_object(attachment) or attachment.get("type") != _DEFERRED:
        return ""
    return str(attachment.get("toolUseID") or "")


def _answered(entries: Sequence[Entry]) -> set[str]:
    """Return the calls that have a result."""
    return {
        str(block.get("tool_use_id"))
        for entry in entries
        for block in _blocks(entry, "tool_result")
    }


def without_deferral(entries: Sequence[Entry]) -> list[Entry]:
    """Return the *entries* for a turn that begins with a new message.

    Without its mark, a call nobody continues counts as interrupted instead of
    being carried out before the user's message. What follows the mark is linked
    to the entry before it.
    """
    answered = _answered(entries)
    parents: dict[object, object] = {}
    kept: list[Entry] = []
    for entry in entries:
        call = _deferred_call(entry)
        parent = entry.get("parentUuid")
        parent = parents.get(parent, parent)
        if call and call not in answered:
            parents[entry.get("uuid")] = parent
        elif parent != entry.get("parentUuid"):
            kept.append({**entry, "parentUuid": parent})
        else:
            kept.append(entry)
    return kept


def is_complete(entries: Sequence[Entry], begun: int, call: str) -> bool:
    """Return whether all is stored that resuming the deferred *call* needs.

    The entries of this process follow the *begun* ones it started from. The
    mark of the call is linked to them without a gap, and every other call of
    its message has a result.
    """
    known = {entry.get("uuid") for entry in entries[:begun]}
    fresh = {entry["uuid"]: entry for entry in entries[begun:] if entry.get("uuid")}
    marks = [entry for entry in fresh.values() if _deferred_call(entry) == call]
    if not marks or call in _answered(entries):
        return False
    parent = marks[-1].get("parentUuid")
    seen: set[object] = set()
    while parent in fresh and parent not in seen:
        seen.add(parent)
        parent = fresh[parent].get("parentUuid")
    if parent is not None and parent not in known:
        return False
    return _open_calls(entries, call) == {call}


def _open_calls(entries: Sequence[Entry], call: str) -> set[str]:
    """Return the calls without a result in the message that made *call*."""
    messages: dict[str, set[str]] = {}
    for entry in entries:
        message = entry.get("message")
        if entry.get("type") == "assistant" and is_object(message):
            calls = messages.setdefault(str(message.get("id") or ""), set())
            calls.update(str(use.get("id")) for use in _blocks(entry, "tool_use"))
    asked = next((calls for calls in messages.values() if call in calls), set[str]())
    return asked - _answered(entries)
