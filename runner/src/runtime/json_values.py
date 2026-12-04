"""Narrowing of untyped values: decoded JSON, guest probes, backend payloads."""

from __future__ import annotations

from typing import Any, TypeGuard


def is_dict(value: object) -> TypeGuard[dict[object, object]]:
    """Whether *value* is a dict; its keys and values are still to be checked."""
    return isinstance(value, dict)


def is_json_array(value: object) -> TypeGuard[list[Any]]:
    """Whether a decoded JSON value is an array; its items are still unchecked."""
    return isinstance(value, list)
