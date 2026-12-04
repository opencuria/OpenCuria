"""Realtime payloads assembled from service results the runner does not type.

Most emits build their payload as a literal that type checking holds to the
event's contract type. Payloads that carry service results (desktop lease
states, process records, inventory snapshots) are checked here at runtime
before they leave: keys the contract does not declare are dropped (the
backend ignores them as well) and nothing is coerced.
"""

from __future__ import annotations

from typing import Any, TypeGuard, TypeVar

from pydantic import TypeAdapter, ValidationError

from src.generated import realtime_runner as protocol

P = TypeVar("P")

_adapters: dict[str, TypeAdapter[Any]] = {}


class PayloadContractError(ValueError):
    """A payload assembled for the backend does not conform to its event."""


def _is_object(data: object) -> TypeGuard[dict[str, Any]]:
    """Whether decoded JSON is an object (its keys are strings)."""
    return isinstance(data, dict)


def json_object(data: object) -> dict[str, Any] | None:
    """Return a backend payload that is a JSON object, otherwise ``None``.

    Handlers stay total on malformed input: they answer a payload of another
    type, or one missing keys, with a structured error instead of raising.
    """
    return data if _is_object(data) else None


def conform(
    event: protocol.RunnerToBackendEvent[P] | protocol.RunnerToBackendCall[P, Any],
    data: object,
) -> P:
    """Return *data* as *event*'s payload, or raise ``PayloadContractError``."""
    adapter = _adapters.get(event)
    if adapter is None:
        adapter = _adapters[event] = TypeAdapter(event.payload)
    try:
        payload: P = adapter.validate_python(data, strict=True)
    except ValidationError as exc:
        fields = sorted({".".join(map(str, error["loc"])) for error in exc.errors()})
        raise PayloadContractError(
            f"{event} payload does not conform to the realtime contract: "
            + ", ".join(fields)
        ) from exc
    return payload
