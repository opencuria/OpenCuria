"""Incarnation-bound lifecycle evidence, independent of transport ownership."""

from __future__ import annotations

import uuid

import structlog

from src.runtime.json_values import JsonObject
from src.service import WorkspaceService
from src.services.operation_journal import Journal

from .context import current_operation_id

logger = structlog.get_logger(__name__)

#: Checkpoint events after which a stopped guest is proven scrubbed.
_SCRUB_EVENTS = {
    "scrubbed",
    "workspace:stopped",
    "workspace:created",
    "workspace:resumed",
}
#: Checkpoint events that leave the guest initialized.
_INITIALIZING_EVENTS = {
    "workspace:created",
    "workspace:resumed",
    "workspace:credentials_injected",
}


def _proves_scrubbed(proof: JsonObject | None) -> bool:
    """Whether a checkpoint proves a stopped, credential-free guest."""
    return bool(
        proof
        and proof.get("credentials_present") is False
        and proof.get("state") in {"exited", "stopped"}
        and proof.get("event") in _SCRUB_EVENTS
    )


class WorkspaceEvidence:
    """Persist and inspect readiness/scrub proofs at lifecycle effect boundaries."""

    def __init__(self, service: WorkspaceService, journal: Journal) -> None:
        self._service = service
        self.journal = journal

    async def scrub_proof(self, workspace_id: uuid.UUID) -> bool:
        """Verify the durable scrub checkpoint against a fresh unchanged incarnation."""
        observed = await self._service.workspace_incarnation(str(workspace_id))
        if not observed or observed[1] not in {"exited", "stopped"}:
            await self.journal.call(
                self.journal.invalidate_checkpoint, str(workspace_id)
            )
            return False
        proof = await self.journal.call(
            self.journal.proof, str(workspace_id), observed[0]
        )
        return _proves_scrubbed(proof)

    async def checkpoint(
        self, workspace_id: uuid.UUID, event: str, *, credentials_present: bool | None
    ) -> None:
        """Checkpoint scrub/readiness against inspected identity, not caller flags."""
        if event in {"injecting", "scrubbing"}:
            await self.journal.call(
                self.journal.invalidate_checkpoint, str(workspace_id)
            )
            return
        try:
            observed = await self._service.workspace_incarnation(str(workspace_id))
        except Exception:
            # A failed inspection or transport is not proof: no checkpoint.
            logger.debug("checkpoint_inspection_failed", exc_info=True)
            observed = None
        if observed:
            await self.journal.call(
                self.journal.checkpoint,
                str(workspace_id),
                observed[0],
                {
                    "event": event,
                    "state": observed[1],
                    "operation_id": current_operation_id(),
                    "credentials_present": credentials_present,
                    "initialized": event in _INITIALIZING_EVENTS,
                },
            )
