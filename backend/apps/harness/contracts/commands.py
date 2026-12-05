"""Wire format of durable commands between the API and the execution process.

The API process enqueues a JSON payload; the execution owner claims it, runs the
operation once and publishes a :data:`CommandResult`. Both sides only ever see
these shapes, encrypted at rest by the command repository.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypeAlias, TypedDict

from pydantic import JsonValue, TypeAdapter

from apps.harness.json_types import JsonObject, parse_object


class CommandError(TypedDict):
    """Why an execution request failed, rebuilt into an exception by the waiter."""

    type: str
    code: str
    message: str
    resource: NotRequired[str]
    identifier: NotRequired[str | None]


class CommandSucceeded(TypedDict):
    """The operation ran; ``value`` is its JSON reply."""

    ok: Literal[True]
    value: JsonValue


class CommandFailed(TypedDict):
    """The operation was refused, failed or never completed."""

    ok: Literal[False]
    error: CommandError


CommandResult: TypeAlias = CommandSucceeded | CommandFailed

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
