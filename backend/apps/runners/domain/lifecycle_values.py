"""Workspace lifecycle values as the /frontend realtime contract names them.

Stored statuses, operations and sharing levels are TextChoices strings;
realtime payloads carry the contract's value sets (the REST WorkspaceStatus,
WorkspaceOperation and WorkspaceSharing enums). A value outside them can only come from a corrupt row and is refused
before anything is emitted.
"""

from __future__ import annotations

from typing import TypeGuard, get_args

from common.generated.realtime_frontend import (
    WorkspaceOperation,
    WorkspaceSharing,
    WorkspaceStatus,
)

_STATUSES: frozenset[str] = frozenset(get_args(WorkspaceStatus))
_OPERATIONS: frozenset[str] = frozenset(get_args(WorkspaceOperation))
_SHARING: frozenset[str] = frozenset(get_args(WorkspaceSharing))


def _is_status(value: str) -> TypeGuard[WorkspaceStatus]:
    return value in _STATUSES


def _is_operation(value: str) -> TypeGuard[WorkspaceOperation]:
    return value in _OPERATIONS


def _is_sharing(value: str) -> TypeGuard[WorkspaceSharing]:
    return value in _SHARING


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


def realtime_sharing(value: str) -> WorkspaceSharing:
    """Return a stored sharing level as its contract value."""
    if not _is_sharing(value):
        raise ValueError(f"Unknown workspace sharing {value!r}")
    return value
