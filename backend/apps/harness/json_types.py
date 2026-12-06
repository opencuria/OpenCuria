"""JSON shapes of the harness's persisted columns and command payloads."""

from __future__ import annotations

from typing import Any, TypeAlias

from pydantic import JsonValue, TypeAdapter
from typing_extensions import TypeIs

#: A decoded JSON object (persisted JSON columns, durable command payloads).
JsonObject: TypeAlias = dict[str, JsonValue]

_OBJECT = TypeAdapter[JsonObject](JsonObject)


def parse_object(raw: str) -> JsonObject:
    """Decode a JSON document that must be an object.

    Raises ``pydantic.ValidationError`` (a ``ValueError``) for anything else.
    """
    return _OBJECT.validate_json(raw)


def is_object(value: object) -> TypeIs[dict[str, Any]]:
    """Whether a decoded JSON value is an object (string keys, any values)."""
    return isinstance(value, dict)


def is_array(value: object) -> TypeIs[list[Any]]:
    """Whether a decoded JSON value is an array."""
    return isinstance(value, list)


def dict_items(value: object) -> list[dict[str, Any]]:
    """Return the objects of a decoded JSON array; anything else has none."""
    if not is_array(value):
        return []
    return [item for item in value if is_object(item)]
