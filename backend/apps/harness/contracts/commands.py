"""Wire format of durable commands between the API and the execution process.

The API process enqueues a JSON payload; the execution owner claims it, runs the
operation once and publishes a :data:`CommandResult`. Both sides only ever see
these shapes, encrypted at rest by the command repository.

During an update the two are of different releases. The shapes only grow by optional
keys, and a reader ignores the ones its release does not know.
"""

from __future__ import annotations

import uuid
from typing import Literal, NotRequired, TypeAlias, TypedDict

from pydantic import JsonValue, TypeAdapter

from apps.harness.contracts.runs import EditOptions, StartRunOptions
from apps.harness.json_types import JsonObject, parse_object

#: The worker died or stopped while it carried the request out.
INTERRUPTED_CODE = "execution_interrupted"
#: The operation failed unexpectedly; the log says why.
FAILED_CODE = "execution_failed"
#: The message reached the chat another way than this request asks for.
MESSAGE_ALREADY_SENT_CODE = "message_already_sent"


class SessionCommand(TypedDict):
    """Payload of ``abort`` and ``delete``: the session they act on."""

    session_id: uuid.UUID


class StartCommand(TypedDict):
    """Payload of ``start``; ``expected_settings`` fences a queued prompt.

    ``left`` marks a message nobody waits for (``left_messages``).
    """

    session_id: uuid.UUID
    prompt: str
    expected_settings: NotRequired[JsonObject | None]
    options: NotRequired[StartRunOptions]
    left: NotRequired[bool]


class EditCommand(TypedDict):
    """Payload of ``edit``: the replaced user message and its new prompt."""

    session_id: uuid.UUID
    message_id: uuid.UUID
    prompt: str
    expected_settings: NotRequired[JsonObject | None]
    options: NotRequired[EditOptions]


class SteerCommand(TypedDict):
    """Payload of ``steer``: a message for the running turn; ``left`` as in ``start``."""

    session_id: uuid.UUID
    prompt: str
    user_id: NotRequired[int | None]
    left: NotRequired[bool]
    skill_ids: NotRequired[list[str]]
    client_message_ids: NotRequired[list[str]]


class WithdrawCommand(TypedDict):
    """Payload of ``withdraw``: the queued steer to take back."""

    session_id: uuid.UUID
    steer_id: str


class PermissionCommand(TypedDict):
    """Payload of ``permission``: the user's answer to a permission gate."""

    session_id: uuid.UUID
    request_id: uuid.UUID
    response: str


class QuestionCommand(TypedDict):
    """Payload of ``question``: the user's answers to a question gate."""

    session_id: uuid.UUID
    question_id: uuid.UUID
    answers: list[JsonValue]
    reject: NotRequired[bool]


class CommandError(TypedDict):
    """Why an execution request failed, rebuilt into an exception by the waiter."""

    type: str
    code: str
    message: str
    resource: NotRequired[str]
    identifier: NotRequired[str | None]
    #: Of a steer: no run has the message. Workers of earlier releases do not tell.
    undelivered: NotRequired[bool]


class CommandSucceeded(TypedDict):
    """The operation ran; ``value`` is its JSON reply."""

    ok: Literal[True]
    value: JsonValue


class CommandFailed(TypedDict):
    """The operation was refused, failed or never completed."""

    ok: Literal[False]
    error: CommandError


CommandResult: TypeAlias = CommandSucceeded | CommandFailed


class PermissionReply(TypedDict):
    """Reply of ``permission``: the stored decision and how long it is kept."""

    decision: str
    remember: str


class QuestionReply(TypedDict):
    """Reply of ``question``: the stored status and whether a waiter resumed."""

    status: str
    resumed: NotRequired[bool]


_RESULT = TypeAdapter[CommandResult](CommandResult)


def failure(code: str, message: str, *, kind: str = "ConflictError") -> CommandFailed:
    """Return a failed result without a resource (stops, crashes, interruptions)."""
    return {"ok": False, "error": {"type": kind, "code": code, "message": message}}


def parse_result(raw: str) -> CommandResult:
    """Validate a decrypted result document."""
    return _RESULT.validate_json(raw)


def parse_payload(raw: str) -> JsonObject:
    """Validate a decrypted payload document (a JSON object)."""
    return parse_object(raw)
