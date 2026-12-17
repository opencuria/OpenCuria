"""Compact builders for strict JSON Schema tool inputs.

Every object rejects unknown properties so a mistyped argument fails with a
clear validation message instead of being silently ignored.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from pydantic import JsonValue

#: A JSON Schema document or property, as the MCP ``tools/list`` sends it.
JsonSchema = dict[str, JsonValue]


def obj(
    properties: Mapping[str, JsonSchema], required: tuple[str, ...] = ()
) -> JsonSchema:
    """Return a closed object schema."""
    closed: dict[str, JsonValue] = dict(properties.items())
    schema: JsonSchema = {
        "type": "object",
        "properties": closed,
        "additionalProperties": False,
    }
    if required:
        names: list[JsonValue] = list(required)
        schema["required"] = names
    return schema


def string(description: str, **extra: JsonValue) -> JsonSchema:
    """Return a string property."""
    return {"type": "string", "description": description, **extra}


def integer(description: str, **extra: JsonValue) -> JsonSchema:
    """Return an integer property (pass ``minimum``/``maximum``/``default``)."""
    return {"type": "integer", "description": description, **extra}


def boolean(description: str, **extra: JsonValue) -> JsonSchema:
    """Return a boolean property."""
    return {"type": "boolean", "description": description, **extra}


def enum(values: Sequence[str], description: str, **extra: JsonValue) -> JsonSchema:
    """Return a string property restricted to *values*."""
    allowed: list[JsonValue] = list(values)
    return {"type": "string", "enum": allowed, "description": description, **extra}


def array(items: JsonSchema, description: str, **extra: JsonValue) -> JsonSchema:
    """Return an array property."""
    return {"type": "array", "items": items, "description": description, **extra}


def string_list(description: str, **extra: JsonValue) -> JsonSchema:
    """Return an array of non-empty strings."""
    return array({"type": "string", "minLength": 1}, description, **extra)


def limit(default: int, maximum: int) -> JsonSchema:
    """Return the shared page-size property."""
    return integer(
        f"Maximum number of items to return (default {default}).",
        minimum=1,
        maximum=maximum,
        default=default,
    )


OFFSET = integer(
    "Number of items to skip, for paging (use next_offset from the previous response).",
    minimum=0,
    default=0,
)

WAIT_SECONDS = integer(
    "Seconds to wait for the agent to finish its turn or ask for input before "
    "returning (0 = return immediately, max 120). Use 30-90 to get the reply in "
    "the same call; if the agent is still working afterwards, call chat_read with "
    "wait_seconds again.",
    minimum=0,
    maximum=120,
    default=0,
)

ORGANIZATION = string(
    "Organization ID, slug or name to act in. Usually omit it: IDs and names of "
    "workspaces, chats, plugins and scheduled tasks name their organization, and "
    "lists cover every organization. Pass it when a name exists in several "
    "organizations, or to create something when the user belongs to several."
)
