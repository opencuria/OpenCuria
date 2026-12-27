"""Store what a turn did: exactly once, also through a short database outage.

A turn only goes on once such an event is stored
(:data:`~apps.harness.contracts.engine.DURABLE_EVENTS`). So no value an engine or
a tool delivers may make it unstorable, and an attempt whose outcome the lost
connection hid must be repeatable.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from apps.harness.contracts.engine import DURABLE_EVENTS
from apps.harness.json_types import is_array, is_object
from common.database_outages import outlast_outage

from .stream_buffer import storable_text

#: Bounds of the columns an event's values go to.
_LIMITS = {"call_id": 255, "queued_id": 255, "title": 512}


def _storable(value: object) -> object:
    """Return a JSON *value* with only text that any database takes."""
    if isinstance(value, str):
        return storable_text(value)
    if is_object(value):
        return {storable_text(key): _storable(item) for key, item in value.items()}
    if is_array(value):
        return [_storable(item) for item in value]
    return value


def storable_event(event: dict[str, Any]) -> dict[str, Any]:
    """Return *event* as it can be stored."""
    storable = {key: _storable(value) for key, value in event.items()}
    for name, limit in _LIMITS.items():
        value = storable.get(name)
        if isinstance(value, str):
            storable[name] = value[:limit]
    return storable


async def store_event(
    event: dict[str, Any], record: Callable[[dict[str, Any]], Awaitable[None]]
) -> None:
    """Hand *event* to *record*, again and again while the database is away.

    ``record_id`` tells *record* that it sees the same event again. Streamed
    text passes as it is: its buffer joins what a provider split.
    """
    if event.get("type") == "part_updated":
        await record(event)
        return
    storable = storable_event(event)
    if event.get("type") not in DURABLE_EVENTS:
        await record(storable)
        return
    storable["record_id"] = str(uuid.uuid4())
    await outlast_outage(partial(record, storable))
