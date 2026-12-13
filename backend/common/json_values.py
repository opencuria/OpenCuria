"""Parse untrusted JSON into typed values (``pydantic.JsonValue``)."""

from __future__ import annotations

from pydantic import JsonValue, TypeAdapter, ValidationError

_JSON: TypeAdapter[JsonValue] = TypeAdapter(JsonValue)

#: A JSON object with typed values.
JsonObject = dict[str, JsonValue]


def parse_json(raw: str | bytes) -> JsonValue:
    """Return the JSON value *raw* encodes.

    Raises:
        ValueError: When *raw* is not valid UTF-8 JSON.
    """
    try:
        return _JSON.validate_json(raw)
    except ValidationError as exc:
        raise ValueError("Invalid JSON") from exc


def parse_json_object(raw: str | bytes) -> JsonObject | None:
    """Return the JSON object *raw* encodes; None for other JSON values.

    Raises:
        ValueError: When *raw* is not valid UTF-8 JSON.
    """
    value = parse_json(raw)
    return value if isinstance(value, dict) else None


def json_object(value: JsonValue) -> JsonObject | None:
    """Return *value* when it is a JSON object, else None."""
    return value if isinstance(value, dict) else None
