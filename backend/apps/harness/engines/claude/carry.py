"""What a Claude turn takes to another execution worker besides its transcript.

The state is what ``contracts/handover/run.schema.json`` describes as
``ClaudeState``. Two releases read it, so it only ever grows by optional fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import TypeAdapter, ValidationError

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.contracts.steering import SteerEntry
from apps.harness.json_types import JsonObject
from apps.harness.providers.base import Usage

from .deferred_calls import DeferredCall


@dataclass(frozen=True)
class ClaudeState:
    """A Claude turn whose transcript waits for one deferred tool call."""

    #: The transcript the CLI resumes.
    transcript: str
    #: The call the CLI carries out first.
    pending: DeferredCall
    #: The main agent's open step, its message and what that used.
    step: int
    message_id: str
    message_usage: Usage
    #: What the closed steps used, those of subagents included.
    finished_usage: Usage
    #: What the turn used so far.
    usage: Usage
    #: What the CLI counts for the whole conversation, earlier turns included.
    cli_cost: float
    #: Messages of the model that count against its limit.
    turns: int = 0
    #: Calls the chat shows and the model has yet to ask for again.
    refused: list[DeferredCall] = field(default_factory=list[DeferredCall])
    once_approved: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    #: Messages of the user that the chat shows and the CLI has not taken.
    arrived: list[SteerEntry] = field(default_factory=list[SteerEntry])
    #: Names of the skills written for the turn; their folders stay in place.
    skills: list[str] = field(default_factory=list[str])


_STATE = TypeAdapter(ClaudeState)


def pack_turn(state: ClaudeState) -> JsonObject:
    """Return the state another worker continues the turn from."""
    return _STATE.dump_python(state, mode="json")


def open_turn(packed: JsonObject, transcript: str) -> ClaudeState:
    """Read the state of the turn whose session is bound to *transcript*.

    Raises:
        HandoverStateError: When this release cannot continue from it.
    """
    try:
        state = _STATE.validate_python(packed)
    except ValidationError:
        # The error quotes the conversation.
        raise HandoverStateError from None
    if state.transcript != transcript:
        raise HandoverStateError
    return state
