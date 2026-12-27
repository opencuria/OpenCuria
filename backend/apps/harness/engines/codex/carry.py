"""What a Codex turn takes to another execution worker besides its checkpoint.

The state is what ``contracts/handover/run.schema.json`` describes as
``CodexState``. Two releases read it, so it only ever grows by optional fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import TypeAdapter, ValidationError

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.contracts.steering import SteerEntry
from apps.harness.json_types import JsonObject
from apps.harness.providers.base import Usage


@dataclass(frozen=True)
class PutOffCall:
    """A managed call that was not carried out and how far the chat followed it."""

    #: The id of its first attempt, which the chat and its requests know it by.
    id: str
    tool: str
    arguments: dict[str, Any]
    title: str = ""
    #: The user was asked to allow the call.
    asked: bool = False
    approved: bool = False
    #: The call was announced as running; it waits for the user's answers.
    started: bool = False


@dataclass(frozen=True)
class CodexState:
    """A turn whose thread, stored on its own, was interrupted between two steps."""

    #: The thread that is resumed.
    thread: str
    #: What the model has to know to go on; the chat does not show it.
    note: str
    #: What the turn used so far.
    usage: Usage
    #: The answer's text so far.
    output: str = ""
    #: Calls the chat shows and the model has yet to ask for again.
    put_off: list[PutOffCall] = field(default_factory=list[PutOffCall])
    #: Messages of the user that the chat shows and the model has not read.
    unread: list[SteerEntry] = field(default_factory=list[SteerEntry])
    once_approved: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    #: The ended subagents by their thread, as their events describe them.
    subagents: dict[str, dict[str, Any]] = field(
        default_factory=dict[str, dict[str, Any]]
    )


_STATE = TypeAdapter(CodexState)


def pack_turn(state: CodexState) -> JsonObject:
    """Return the state another worker continues the turn from."""
    return _STATE.dump_python(state, mode="json")


def open_turn(packed: JsonObject, thread: str) -> CodexState:
    """Read the state of the turn whose session is bound to *thread*.

    Raises:
        HandoverStateError: When this release cannot continue from it.
    """
    try:
        state = _STATE.validate_python(packed)
    except ValidationError:
        # The error quotes the conversation.
        raise HandoverStateError from None
    if state.thread != thread:
        raise HandoverStateError
    return state
