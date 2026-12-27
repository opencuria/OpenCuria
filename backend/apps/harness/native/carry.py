"""Take a native turn to another execution worker and go on with it there.

The state is what ``contracts/handover/run.schema.json`` describes as
``NativeState``. Two releases read it, so it only ever grows by optional fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import TypeAdapter, ValidationError

from apps.harness.contracts.engine import RunResult
from apps.harness.contracts.handover import HANDOVER_FINISH, HandoverStateError
from apps.harness.contracts.steering import SteerEntry
from apps.harness.json_types import JsonObject
from apps.harness.mcp_client.reload import PluginChange
from apps.harness.mcp_client.runtime import RuntimeChange
from apps.harness.native.turn import NativeTurn, RoundCall, Totals
from apps.harness.providers.base import LLMMessage, Usage


@dataclass
class NativeState:
    """Everything a turn needs to go on from the place where it paused."""

    #: Provider steps begun; all of them are complete.
    step: int
    messages: list[LLMMessage]
    usage: Usage
    last_step: Usage
    opening: bool = False
    round: list[RoundCall] = field(default_factory=list[RoundCall])
    recent_calls: list[str] = field(default_factory=list[str])
    once_approved: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    arrived: list[SteerEntry] = field(default_factory=list[SteerEntry])
    compaction_due: bool = False
    refused_reads: list[str] = field(default_factory=list[str])
    notice: str = ""
    #: What the model was offered, to tell it what changed on the way.
    tools: list[str] = field(default_factory=list[str])
    skills: list[str] = field(default_factory=list[str])


_STATE = TypeAdapter(NativeState)


def _offered(turn: NativeTurn) -> tuple[list[str], list[str]]:
    """Return the names of the tools and of the loadable skills of *turn*."""
    catalog = turn.opts.skill_catalog
    skills = [entry.identifier for entry in catalog.entries()] if catalog else []
    return [schema.name for schema in turn.schemas], skills


def pause_turn(turn: NativeTurn) -> RunResult:
    """Return the result of a turn that another worker continues."""
    tools, skills = _offered(turn)
    state = NativeState(
        step=turn.step,
        messages=turn.messages,
        usage=turn.totals.usage,
        last_step=turn.totals.last_step,
        opening=turn.opening,
        round=turn.round,
        recent_calls=turn.recent_calls,
        once_approved=sorted(turn.opts.once_approved),
        arrived=turn.arrived,
        compaction_due=turn.compaction_due,
        refused_reads=sorted(turn.refused_reads),
        notice=turn.notice,
        tools=tools,
        skills=skills,
    )
    result = turn.totals.result("", turn.step, HANDOVER_FINISH)
    result.handover = _STATE.dump_python(state, mode="json")
    return result


def _missing(names: list[str], others: list[str]) -> list[str]:
    """Return the *names* that *others* lacks, in their order."""
    known = set(others)
    return [name for name in names if name not in known]


def resume_turn(turn: NativeTurn, state: JsonObject) -> None:
    """Put *turn* back to where another worker paused it.

    Raises:
        HandoverStateError: When this release cannot read the state.
    """
    try:
        carried = _STATE.validate_python(state)
    except ValidationError:
        # The error quotes the conversation.
        raise HandoverStateError from None
    turn.step = carried.step
    turn.messages = carried.messages
    turn.totals = Totals(carried.last_step, carried.usage)
    turn.opening = carried.opening
    turn.round = carried.round
    turn.recent_calls = carried.recent_calls
    turn.opts.once_approved = set(carried.once_approved)
    turn.arrived = carried.arrived
    turn.compaction_due = carried.compaction_due
    turn.refused_reads = set(carried.refused_reads)
    tools, skills = _offered(turn)
    change = PluginChange(
        tools=RuntimeChange(
            added_tools=_missing(tools, carried.tools),
            removed_tools=_missing(carried.tools, tools),
        ),
        added_skills=_missing(skills, carried.skills),
        removed_skills=_missing(carried.skills, skills),
    )
    notes = [carried.notice, change.message() if change else ""]
    turn.notice = "\n\n".join(note for note in notes if note)
