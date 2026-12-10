"""Realtime payloads checked against the contract at the runner's boundary.

Most emits build their payload as a literal that type checking holds to the
event's contract type. Payloads that carry service results (desktop lease
states, process records, inventory snapshots) are checked here at runtime
before they leave (``conform``), and every backend payload is checked when it
arrives (``accept``, used by ``Connection._on``): keys the contract does not
declare are dropped (the other side ignores them as well) and nothing is
coerced.
"""

from __future__ import annotations

from typing import Any, TypeGuard, TypeVar

from pydantic import TypeAdapter, ValidationError

from src.generated import realtime_runner as protocol

P = TypeVar("P")
A = TypeVar("A")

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


#: A catalogue event in either direction; its ``payload`` is the payload type.
_CatalogueEvent = (
    protocol.RunnerToBackendEvent[Any]
    | protocol.RunnerToBackendCall[Any, Any]
    | protocol.BackendToRunnerEvent[Any]
    | protocol.BackendToRunnerCall[Any, Any]
)


def _adapter(event: _CatalogueEvent) -> TypeAdapter[Any]:
    """Return the cached validator of *event*'s payload type."""
    adapter = _adapters.get(event)
    if adapter is None:
        adapter = _adapters[event] = TypeAdapter(event.payload)
    return adapter


def _contract_error(event: str, exc: ValidationError) -> PayloadContractError:
    """Name the fields of a payload that are off the contract (never its values).

    Raised ``from None``: pydantic's error text quotes the offending values
    (guest output, process records), and callers log this error with its
    traceback.
    """
    fields = sorted(
        {".".join(map(str, error["loc"])) for error in exc.errors(include_input=False)}
    )
    return PayloadContractError(
        f"{event} payload does not conform to the realtime contract: "
        + (", ".join(fields) or "not an object")
    )


def conform(
    event: protocol.RunnerToBackendEvent[P] | protocol.RunnerToBackendCall[P, Any],
    data: object,
) -> P:
    """Return *data* as *event*'s payload, or raise ``PayloadContractError``."""
    try:
        payload: P = _adapter(event).validate_python(data, strict=True)
    except ValidationError as exc:
        raise _contract_error(event, exc) from None
    return payload


def accept(
    event: protocol.BackendToRunnerEvent[P] | protocol.BackendToRunnerCall[P, Any],
    data: object,
) -> P:
    """Return a backend payload as *event*'s type, or raise ``PayloadContractError``."""
    try:
        payload: P = _adapter(event).validate_python(data, strict=True)
    except ValidationError as exc:
        raise _contract_error(event, exc) from None
    return payload


_ack_adapters: dict[str, TypeAdapter[Any]] = {}


def conform_ack(event: protocol.BackendToRunnerCall[Any, A], data: object) -> A:
    """Return *data* as the answer to the call *event*, or raise ``PayloadContractError``."""
    adapter = _ack_adapters.get(event)
    if adapter is None:
        adapter = _ack_adapters[event] = TypeAdapter(event.ack)
    try:
        ack: A = adapter.validate_python(data, strict=True)
    except ValidationError as exc:
        raise _contract_error(event, exc) from None
    return ack
