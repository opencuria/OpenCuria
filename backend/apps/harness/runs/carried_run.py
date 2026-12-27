"""What a run takes along to the next worker besides its engine's own state.

The JSON is a contract between two releases (``contracts/handover``): it only
grows by optional keys, and what cannot be read is never guessed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Self

from cryptography.fernet import InvalidToken
from pydantic import TypeAdapter, ValidationError

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.contracts.steering import SteerEntry
from apps.harness.json_types import JsonObject
from common.utils import decrypt_value

from .state import AdmittedTurn

#: Version of the state (``v``) this release writes and reads.
STATE_VERSION = 1

#: Engines whose runs can go on in another worker. The runs of others would end
#: in the worker they began in.
PAUSABLE_ENGINES = frozenset({"native", "claude", "codex"})

#: Context keys that name the parts a run still writes to.
_PART_KEYS = (
    "text_part_id",
    "reasoning_part_id",
    "tool_parts",
    "step_parts",
    "subtask_parts",
)


@dataclass(frozen=True)
class CarriedRun:
    """The settings of a turn, fixed since its admission, and its open ends."""

    mode: str
    agent_name: str
    model: str
    reasoning_effort: str
    depth: int
    max_depth: int
    user_message_id: str
    initiated_by_id: int | None = None
    account_ids: dict[str, str] = field(default_factory=dict[str, str])
    provider_turn_id: uuid.UUID | None = None
    provider_turn_holder: str | None = None
    text_part_id: str | None = None
    reasoning_part_id: str | None = None
    tool_parts: dict[str, str] = field(default_factory=dict[str, str])
    step_parts: dict[str, str] = field(default_factory=dict[str, str])
    subtask_parts: dict[str, str] = field(default_factory=dict[str, str])
    #: Messages the user queued that the run has not taken yet.
    steers: list[SteerEntry] = field(default_factory=list[SteerEntry])
    #: Finished screen recordings the answer is to show at its end.
    recordings: list[str] = field(default_factory=list[str])
    #: The provider-turn hold of the title the chat was still to get.
    title_holder: str = ""

    @classmethod
    def of(
        cls,
        turn: AdmittedTurn,
        context: dict[str, Any],
        *,
        steers: list[SteerEntry],
        recordings: list[str],
        title_holder: str,
    ) -> Self:
        """Read what a paused run takes along from its local context."""
        session = turn["session"]
        return cls(
            mode=session.mode,
            agent_name=session.agent_name or "",
            model=session.model or "",
            reasoning_effort=session.reasoning_effort or "",
            depth=turn["depth"],
            max_depth=turn["max_depth"],
            user_message_id=str(context.get("user_message_id") or ""),
            initiated_by_id=context.get("initiated_by_id"),
            account_ids=dict(context.get("account_ids") or {}),
            provider_turn_id=context.get("provider_turn_id"),
            provider_turn_holder=context.get("provider_turn_holder"),
            steers=steers,
            recordings=recordings,
            title_holder=title_holder,
            **{key: context[key] for key in _PART_KEYS if context.get(key)},
        )

    def parts(self) -> dict[str, Any]:
        """Return the context keys that name the parts the run writes to."""
        return {
            "text_part_id": self.text_part_id,
            "reasoning_part_id": self.reasoning_part_id,
            "tool_parts": self.tool_parts,
            "step_parts": self.step_parts,
            "subtask_parts": self.subtask_parts,
        }


@dataclass(frozen=True)
class HandedOverRun:
    """The state of one run between two workers."""

    v: Literal[1]
    engine: str
    #: What the engine continues from (``RunResult.handover``).
    state: dict[str, Any]
    run: CarriedRun


_HANDED_OVER = TypeAdapter(HandedOverRun)
_JSON = TypeAdapter(JsonObject)


def pack_run(engine: str, state: JsonObject, run: CarriedRun) -> JsonObject:
    """Return the state another worker continues the run from."""
    packed = HandedOverRun(STATE_VERSION, engine, dict(state), run)
    return _JSON.validate_python(_HANDED_OVER.dump_python(packed, mode="json"))


def open_run(encrypted: str, engine: str) -> HandedOverRun:
    """Read what another worker, maybe of another release, stored for *engine*.

    Raises:
        HandoverStateError: When this release cannot continue from it.
    """
    try:
        run = _HANDED_OVER.validate_json(decrypt_value(encrypted))
    except (InvalidToken, ValidationError):
        # A validation error quotes the conversation.
        raise HandoverStateError from None
    if run.engine != engine or engine not in PAUSABLE_ENGINES:
        raise HandoverStateError
    return run
