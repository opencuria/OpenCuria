"""Workspace lifecycle values as the /frontend realtime contract names them.

Stored statuses and operations are TextChoices strings; realtime payloads
carry the contract's value sets (the REST WorkspaceStatus/WorkspaceOperation
enums). A value outside them can only come from a corrupt row and is refused
before anything is emitted.
"""

from __future__ import annotations

from typing import TypeGuard, get_args

from common.generated.realtime_frontend import WorkspaceOperation, WorkspaceStatus

_STATUSES: frozenset[str] = frozenset(get_args(WorkspaceStatus))
_OPERATIONS: frozenset[str] = frozenset(get_args(WorkspaceOperation))


def _is_status(value: str) -> TypeGuard[WorkspaceStatus]:
    return value in _STATUSES


def _is_operation(value: str) -> TypeGuard[WorkspaceOperation]:
    return value in _OPERATIONS


def realtime_status(value: str) -> WorkspaceStatus:
    """Return a stored workspace status as its contract value."""
    if not _is_status(value):
        raise ValueError(f"Unknown workspace status {value!r}")
    return value


def realtime_operation(value: str | None) -> WorkspaceOperation | None:
    """Return a stored blocking operation as its contract value (or none)."""
    if value is None:
        return None
    if not _is_operation(value):
        raise ValueError(f"Unknown workspace operation {value!r}")
    return value
