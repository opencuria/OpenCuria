"""Narrowing of untyped values: decoded JSON, guest probes, backend payloads."""

from __future__ import annotations

from typing import Any, TypeAlias, TypeGuard

#: A decoded JSON object (``qemu-img info``, publication markers): its keys
#: are strings, its values are checked where they are read.
JsonObject: TypeAlias = dict[str, Any]


def is_dict(value: object) -> TypeGuard[dict[object, object]]:
    """Whether *value* is a dict; its keys and values are still to be checked."""
    return isinstance(value, dict)


def is_json_object(value: object) -> TypeGuard[JsonObject]:
    """Whether a decoded JSON value is an object (its keys are strings)."""
    return isinstance(value, dict)


def is_json_array(value: object) -> TypeGuard[list[Any]]:
    """Whether a decoded JSON value is an array; its items are still unchecked."""
    return isinstance(value, list)
