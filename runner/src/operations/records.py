"""What journaled operations and runtime snapshots say, without any effect."""

from __future__ import annotations

import structlog

from src.generated import realtime_runner as protocol
from src.realtime import PayloadContractError, conform
from src.runtime.base import RuntimeStatus
from src.runtime.json_values import JsonObject
from src.services.operation_journal import OperationRecord

logger = structlog.get_logger(__name__)

#: Publications whose unfinished record still needs effect recovery.
_PUBLICATION_FAILURES = {"image:build_failed", "image_instance:failed"}
_INTERRUPTED_ERROR = "Operation interrupted; resources preserved for retry"


def result_payload(event: str, data: JsonObject) -> protocol.OperationResult | None:
    """Return a journaled outcome as its contract payload, ``None`` if off-contract.

    The backend drops off-contract payloads, so such a record is logged and
    skipped instead of blocking the delivery of the others.
    """
    try:
        return conform(protocol.OPERATION_RESULT, {"event": event, "data": data})
    except PayloadContractError:
        logger.warning(
            "operation_result_off_contract",
            operation_id=data.get("operation_id"),
            exc_info=True,
        )
        return None


def public_identity(identity: JsonObject) -> JsonObject:
    """Return an identity without its internal failure event."""
    return {k: v for k, v in identity.items() if k != "failure_event"}


def interrupted(identity: JsonObject) -> JsonObject:
    """Return the terminal result of an interrupted, never-proven operation."""
    return {
        **identity,
        "error": _INTERRUPTED_ERROR,
        "diagnostic_code": "interrupted",
        "outcome_known": False,
        "execution_finished": True,
    }


def unfinished_publication(record: OperationRecord | None) -> bool:
    """Whether a publication's record never reached a terminal result."""
    return bool(
        record
        and record[2] is None
        and record[0].get("failure_event") in _PUBLICATION_FAILURES
    )


def outcome_unknown(record: OperationRecord | None) -> bool:
    """Whether the record's terminal result left the outcome unknown."""
    return bool(record and record[2] and record[2].get("outcome_known") is False)


def foreign_effects(snapshot: JsonObject) -> bool:
    """Whether a guest that is not the runner's may be writing to its storage."""
    return any(
        _may_write(scan.get("resources", [])) for scan in snapshot.get("runtimes", [])
    )


def _may_write(resources: list[JsonObject]) -> bool:
    """Whether a foreign guest that is not off reaches a managed resource."""
    known = {each.get("resource_id"): each for each in resources}
    waiting: list[str] = [
        path
        for guest in resources
        if guest.get("kind") == "foreign_reference"
        and not RuntimeStatus("", str(guest.get("state"))).is_off
        for path in guest.get("dependencies", [])
    ]
    seen: set[str] = set()
    while waiting:
        path = waiting.pop()
        if path in seen:
            continue
        seen.add(path)
        disk = known.get(path)
        if disk is None or disk.get("managed"):
            return True  # Nobody can tell what lies behind an unknown one.
        waiting += disk.get("dependencies", [])
    return False


def terminal_response(response: JsonObject, record: OperationRecord) -> JsonObject:
    """Answer an inspection with the operation's journaled terminal result."""
    result = record[2]
    if not result:
        return response
    return {
        **response,
        "status": "terminal",
        "execution_finished": result.get("execution_finished", False),
        "outcome_known": result.get("outcome_known", "error" not in result),
        "event": record[1],
        "result": result,
    }
