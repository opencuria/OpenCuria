"""Validate untrusted realtime payloads against the generated protocol types.

Runner and client events are input from outside the backend. Handlers parse
them here before any field is read: a payload that does not conform to its
event's contract (``contracts/realtime``) is logged and dropped, keys the
contract does not declare are removed, and nothing is coerced (strict mode).
"""

from __future__ import annotations

from typing import Any, TypeVar

import structlog
from pydantic import TypeAdapter, ValidationError

from common.generated.realtime_frontend import ClientEvent
from common.generated.realtime_runner import (
    BackendToRunnerCall,
    RunnerToBackendCall,
    RunnerToBackendEvent,
)

P = TypeVar("P")
A = TypeVar("A")

logger = structlog.get_logger(__name__)

_adapters: dict[tuple[type, str, str], TypeAdapter[Any]] = {}


def _adapter(event: str, kind: str) -> TypeAdapter[Any]:
    """Return the cached validator of *event*'s ``payload`` or ``ack`` type."""
    key = (type(event), str(event), kind)
    adapter = _adapters.get(key)
    if adapter is None:
        adapter = _adapters[key] = TypeAdapter(getattr(event, kind))
    return adapter


def _rejected(event: str, kind: str, exc: ValidationError) -> None:
    """Log a payload that does not conform, without its (possibly secret) input."""
    logger.warning(
        "realtime_payload_rejected",
        event_name=str(event),
        payload=kind,
        errors=exc.errors(include_url=False, include_input=False),
    )


def parse_payload(
    event: RunnerToBackendEvent[P] | RunnerToBackendCall[P, Any] | ClientEvent[P],
    data: object,
) -> P | None:
    """Return *data* as *event*'s payload, or None when it does not conform."""
    try:
        return _adapter(event, "payload").validate_python(data, strict=True)
    except ValidationError as exc:
        _rejected(event, "payload", exc)
        return None


def parse_ack(event: BackendToRunnerCall[Any, A], data: object) -> A | None:
    """Return a runner's acknowledgement of *event*, or None if it does not conform."""
    try:
        return _adapter(event, "ack").validate_python(data, strict=True)
    except ValidationError as exc:
        _rejected(event, "ack", exc)
        return None
