"""Narrow untrusted JSON (runner replies, scans, socket payloads) without casts.

JSON decoding yields objects with string keys, so a decoded ``dict`` is a
``dict[str, object]`` and a decoded ``list`` a ``list[object]``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeGuard


def is_object(value: object) -> TypeGuard[dict[str, object]]:
    """Whether a decoded JSON value is an object."""
    return isinstance(value, dict)


def is_array(value: object) -> TypeGuard[list[object]]:
    """Whether a decoded JSON value is an array."""
    return isinstance(value, list)


def is_mapping(value: object) -> TypeGuard[Mapping[str, object]]:
    """Whether a decoded JSON value (or a mapping built from one) is a mapping."""
    return isinstance(value, Mapping)
