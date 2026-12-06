"""Result shaping shared by all tool handlers: JSON safety, paging, clipping."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, TypeVar

from pydantic import JsonValue

T = TypeVar("T")
K = TypeVar("K")

#: Paging metadata of a list response: total, returned, has_more, next_offset.
PageMeta = dict[str, int | bool]


def json_safe(value: object) -> JsonValue:
    """Convert UUIDs, dates and decimals recursively into JSON values.

    Raises:
        TypeError: For values JSON cannot represent (like ``json.dumps``).
    """
    if isinstance(value, Mapping):
        return json_safe_object(value)
    if isinstance(value, (list, tuple, set)):
        return [json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float)):
        return value
    return _encode_scalar(value)


def json_safe_object(value: Mapping[K, object]) -> dict[str, JsonValue]:
    """Convert a mapping into a JSON object with string keys."""
    return {str(key): json_safe(item) for key, item in value.items()}


def _encode_scalar(value: object) -> str | float:
    """Encode the non-JSON scalars tool results carry."""
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def timestamp(value: datetime | str | None) -> str | None:
    """Normalize a datetime or ISO string to second precision."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    return value.isoformat(timespec="seconds") if isinstance(value, datetime) else value


def dump(data: object) -> str:
    """Serialize a tool result compactly (readable, no ASCII escaping)."""
    return json.dumps(json_safe(data), ensure_ascii=False, separators=(",", ": "))


def compact(data: dict[str, Any]) -> dict[str, Any]:
    """Drop keys whose value is ``None``, ``""``, ``[]`` or ``{}``.

    Keeps responses short; ``False`` and ``0`` are meaningful and stay.
    """
    return {
        key: value
        for key, value in data.items()
        if value is not None and value != "" and value != [] and value != {}
    }


def paginate(items: list[T], *, limit: int, offset: int) -> tuple[list[T], PageMeta]:
    """Return one page of *items* and the paging metadata for the response."""
    total = len(items)
    page = items[offset : offset + limit]
    has_more = offset + len(page) < total
    meta: PageMeta = {"total": total, "returned": len(page), "has_more": has_more}
    if has_more:
        meta["next_offset"] = offset + len(page)
    return page, meta


def clip(text: str | None, limit: int) -> str:
    """Truncate *text* to *limit* characters with an explicit marker."""
    value = text or ""
    if len(value) <= limit:
        return value
    omitted = len(value) - limit
    return f"{value[:limit]}\n… [truncated {omitted} more characters]"


def preview(text: str | None, limit: int = 160) -> str:
    """Return a single-line preview of *text*."""
    line = " ".join((text or "").split())
    return line if len(line) <= limit else f"{line[: limit - 1]}…"
