"""A message its sender left behind, and how it still reaches the chat.

Steers that came too late for their turn are left as a start for whichever worker
is active next. Nobody waits for the reply, so nobody would send them again: the
request itself goes on until the chat shows the message, a stop ends it, or the
chat refused it for good.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

from pydantic import TypeAdapter

from apps.harness.contracts.commands import (
    FAILED_CODE,
    INTERRUPTED_CODE,
    StartCommand,
    SteerCommand,
)
from apps.harness.contracts.runs import DEFAULT_START_RUN_OPTIONS, StartRunOptions
from apps.harness.contracts.steering import NO_ACTIVE_RUN_CODE, STEER_QUEUE_FULL_CODE
from apps.harness.json_types import JsonObject

#: A chat that took a left message by no means for this long never will.
LEFT_MESSAGE_KEPT_FOR = timedelta(days=1)
#: The longest pause before a chat that refused a left message is asked again.
_LONGEST_PAUSE_SECONDS = 60.0
_START = TypeAdapter(StartCommand)
_STEER = TypeAdapter(SteerCommand)


def left_start(
    session_id: uuid.UUID, prompt: str, options: StartRunOptions
) -> JsonObject:
    """Return the payload of a start nobody waits for."""
    command: StartCommand = {
        "session_id": session_id,
        "prompt": prompt,
        "options": options,
        "left": True,
    }
    payload: JsonObject = _START.dump_python(command, mode="json")
    return payload


def is_left(payload: JsonObject) -> bool:
    """Whether nobody waits for the reply to the request with this payload."""
    return payload.get("left") is True


def next_request(
    kind: str, payload: JsonObject, code: str
) -> tuple[str, JsonObject] | None:
    """Return the request that follows a failed one, None if it was the last.

    A start that did not come about is offered to the turn the chat may be in, and
    a steer no turn took becomes a start. Whether a run took a steer that was
    interrupted is unknown; it is not repeated.
    """
    if not is_left(payload):
        return None
    if kind == "start" and code == INTERRUPTED_CODE:
        return kind, payload
    if kind == "start" and code in {"conflict", FAILED_CODE}:
        start = _START.validate_python(payload)
        options = start.get("options", DEFAULT_START_RUN_OPTIONS)
        steer: SteerCommand = {
            "session_id": start["session_id"],
            "prompt": start["prompt"],
            "user_id": options.user_id,
            "skill_ids": options.skill_ids,
            "client_message_ids": options.client_message_ids,
            "left": True,
        }
        return "steer", _STEER.dump_python(steer, mode="json")
    if kind == "steer" and code in {NO_ACTIVE_RUN_CODE, STEER_QUEUE_FULL_CODE}:
        refused = _STEER.validate_python(payload)
        options = StartRunOptions(
            user_id=refused.get("user_id"),
            skill_ids=refused.get("skill_ids", []),
            client_message_ids=refused.get("client_message_ids", []),
        )
        return "start", left_start(refused["session_id"], refused["prompt"], options)
    return None


def pause_before_next(age_seconds: float) -> float:
    """Return how long to leave a chat alone that is neither idle nor in a turn.

    It ends a turn or cleans up behind one; the longer that takes, the longer.
    """
    return min(max(1.0, age_seconds / 10), _LONGEST_PAUSE_SECONDS)
