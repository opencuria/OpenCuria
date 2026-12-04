"""Narrowing of untyped values: decoded JSON, guest probes, backend payloads."""

from __future__ import annotations

from typing import TypeGuard


def is_dict(value: object) -> TypeGuard[dict[object, object]]:
    """Whether *value* is a dict; its keys and values are still to be checked."""
    return isinstance(value, dict)


def is_json_object(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a value decoded from JSON is an object (its keys are strings)."""
    return isinstance(value, dict)


def is_list(value: object) -> TypeGuard[list[object]]:
    """Whether *value* is a list; its items are still to be checked."""
    return isinstance(value, list)
