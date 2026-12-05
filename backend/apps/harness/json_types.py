"""JSON shapes of the harness's persisted columns and command payloads."""

from __future__ import annotations

from typing import TypeAlias

from pydantic import JsonValue, TypeAdapter

#: A decoded JSON object (persisted JSON columns, durable command payloads).
JsonObject: TypeAlias = dict[str, JsonValue]

_OBJECT = TypeAdapter[JsonObject](JsonObject)


def parse_object(raw: str) -> JsonObject:
    """Decode a JSON document that must be an object.

    Raises ``pydantic.ValidationError`` (a ``ValueError``) for anything else.
    """
    return _OBJECT.validate_json(raw)
