"""What the executor asks the workspace service about physical effects.

Every capability is optional: the executor uses the ones its observer has.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol, runtime_checkable

from src.runtime.json_values import JsonObject

#: A proven terminal outcome of an interrupted operation: event and result.
Outcome = tuple[str, JsonObject]
#: Prove an interrupted operation's outcome from published evidence.
Reconciler = Callable[[JsonObject], Awaitable["Outcome | None"]]


@runtime_checkable
class InventoryObserver(Protocol):
    """Collects the runtime inventory with explicit completeness."""

    async def inventory_for_runner(self) -> JsonObject:
        """Return the inventory snapshot."""
        ...


@runtime_checkable
class IncarnationObserver(Protocol):
    """Reads one workspace's exact runtime identity."""

    async def workspace_incarnation(
        self, workspace_id: str
    ) -> tuple[JsonObject, str] | None:
        """Return the identity and observed state, ``None`` when unproven."""
        ...


@runtime_checkable
class InterruptionRecovery(Protocol):
    """Quiesces the effects an interrupted operation may have left."""

    async def recover_interrupted_operation(self, identity: JsonObject) -> str | None:
        """Quiesce the exact interrupted guests."""
        ...


@runtime_checkable
class WorkspaceEvidenceObserver(Protocol):
    """Reports the physical state of an operation's target workspace."""

    async def operation_workspace_evidence(
        self, identity: JsonObject, snapshot: JsonObject
    ) -> JsonObject:
        """Return the target's status and proven credential presence."""
        ...


@runtime_checkable
class PublicationEvidence(Protocol):
    """Proves an interrupted operation's outcome from published evidence."""

    async def publication_evidence(self, identity: JsonObject) -> Outcome | None:
        """Return the proven outcome, if any."""
        ...
