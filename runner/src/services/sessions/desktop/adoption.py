"""Take over the desktops and recordings an earlier runner process started."""

from __future__ import annotations

import asyncio
import json
import uuid

import structlog

from src.models import DesktopSession

from .lease_store import LeaseRow
from .recordings import DesktopRecordings

logger = structlog.get_logger(__name__)

#: Seconds a maintenance tick spends on taking over before it does the rest.
_ADOPTION_TIMEOUT = 4


class DesktopAdoption(DesktopRecordings):
    """Continue live leases of the runner's last process in the same guest boot."""

    async def _adopt_leases(self, workspace_id: uuid.UUID) -> None:
        """Take over a workspace's live leases, once per runner process.

        A guest that gives no answer is asked again at the next tick; until
        then its leases stay as they are and expire on their own.
        """
        if workspace_id in self._adopted_workspaces:
            return
        try:
            await asyncio.wait_for(self._adopt_owners(workspace_id), _ADOPTION_TIMEOUT)
        except Exception:
            logger.warning(
                "desktop_adoption_pending",
                workspace_id=str(workspace_id),
                exc_info=True,
            )
            return
        self._adopted_workspaces.add(workspace_id)

    async def _adopt_owners(self, workspace_id: uuid.UUID) -> None:
        """Keep the owners whose desktop still runs; the others count as ended."""
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            instance_id = self._get_cached(workspace_id).instance_id
            held = [
                row
                for row in await self.lease_store.list_unfinished(str(workspace_id))
                if row["activated"]
                and row["state"] != "closing"
                and row["epoch"] == self.epoch
                and row["instance_id"] == instance_id
            ]
            if not held:
                return
            ended = await self._other_boot(workspace_id, held)
            for row in ended:
                logger.info(
                    "desktop_owner_ended_with_its_boot", lease_id=row["lease_id"]
                )
                await self.lease_store.mark_closing(row["lease_id"])
            kept = [row for row in held if row not in ended]
            for row in kept:
                for recording in await self.lease_store.recordings(row["lease_id"]):
                    await self._adopt_recording(recording)
            if (
                kept
                and workspace_id not in self._desktop_sessions
                and await self._is_desktop_session_live(workspace_id)
            ):
                generation = await self._next_generation(workspace_id)
                self._desktop_sessions[workspace_id] = DesktopSession(
                    workspace_id, instance_id, generation=generation
                )
                logger.info(
                    "desktop_session_adopted",
                    workspace_id=str(workspace_id),
                    generation=generation,
                )

    async def _other_boot(
        self, workspace_id: uuid.UUID, held: list[LeaseRow]
    ) -> list[LeaseRow]:
        """Return the owners whose desktop ended with an earlier guest boot."""
        instance_id = self._get_cached(workspace_id).instance_id
        if await self._instance_proven_stopped(workspace_id, instance_id):
            return held
        if await self._qemu_display(workspace_id) is not None:
            return []  # QEMU's own display outlives a restart of the guest.
        runtime = self._get_runtime(workspace_id)
        token = await runtime.probe_managed_token(instance_id)
        return [
            row
            for row in held
            if not row["guest_token"] or json.loads(row["guest_token"]) != token
        ]

    async def detach(self) -> None:
        """Leave recordings running for the runner's next process."""
        for waiter in self._recording_waiters.values():
            waiter.cancel()
        await asyncio.gather(*self._recording_waiters.values(), return_exceptions=True)
        self._recording_waiters.clear()
        handles = [*self._recording_handles.values()]
        self._recording_handles.clear()
        for failure in await asyncio.gather(
            *(runtime.process_detach(handle) for runtime, handle in handles),
            return_exceptions=True,
        ):
            if failure is not None:
                logger.warning("recording_local_detach_failed", exc_info=failure)
