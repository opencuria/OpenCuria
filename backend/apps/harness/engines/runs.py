"""Ownership of runs and conservative recovery of runs nobody drives any more."""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Awaitable, Callable, Collection
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Protocol, Unpack

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun
from apps.harness.repositories.engine_runs import (
    INTERRUPTED_ERROR,
    HarnessRunRepository,
)
from apps.harness.repositories.engine_transcripts import (
    AssistantShell,
    HarnessEngineRepository,
    TurnOutcome,
)
from apps.harness.repositories.run_fence import RunFence
from common.database_outages import outlast_outage_sync
from common.exceptions import ConflictError

#: How often a worker renews the runs it drives (one statement for all).
RUN_HEARTBEAT_SECONDS = 30
#: A run not renewed for this long lost its owner, even in a living worker. It
#: exceeds the runner's lease lifetime, so no engine process survives it.
RUN_HEARTBEAT_GRACE_SECONDS = 240
log = structlog.get_logger(__name__)


class LeaseReleaser(Protocol):
    """The runner call that releases a dead worker's agent lease."""

    def desktop_action(
        self, action: str, args: dict[str, Any]
    ) -> Awaitable[dict[str, Any]]:
        """Run one runner desktop lease action."""
        ...


#: Opens workspace access for the session of a run to recover.
LeaseAccess = Callable[[uuid.UUID], Awaitable[LeaseReleaser]]

_CLEANUP_PENDING = "Previous engine process cleanup is pending"
_OWNERSHIP_CHANGED = "Harness session run ownership changed"


class RunOwnership:
    """One worker's fenced authority over a run.

    Every call may be repeated and outlasts a restart of the database: a run
    does not end because it asked at the wrong moment.
    """

    def __init__(
        self,
        run: HarnessRun,
        *,
        repository: type[HarnessRunRepository] | None = None,
    ) -> None:
        self.run_id = run.id
        self.owner_token = run.owner_token
        self.fence = RunFence(run.id, run.owner_token)
        self.repository = repository or HarnessRunRepository

    @property
    def lost(self) -> bool:
        """Whether this worker found out that it does not own the run any more."""
        return self.fence.lost

    async def start(self) -> bool:
        """Claim the new attempt's starting row as running."""
        return await outlast_outage_sync(
            self.repository.start_if_owner, self.run_id, self.owner_token
        )

    async def still_owned(self) -> bool:
        """Whether nobody took the run over; ask before touching its workspace."""
        owned = await outlast_outage_sync(
            self.repository.owns, self.run_id, self.owner_token
        )
        if not owned:
            self.fence.lost = True
        return owned

    async def is_owner_for_finalization(self) -> bool:
        """Retain settlement authority after this owner's closing transition."""
        return await outlast_outage_sync(
            self.repository.is_owner_for_finalization, self.run_id, self.owner_token
        )

    async def settle_shell(self, **shell: Unpack[AssistantShell]) -> bool:
        """Persist a fenced terminal-looking shell without releasing admission."""
        return await outlast_outage_sync(
            partial(
                HarnessEngineRepository.settle_owned_shell,
                self.run_id,
                self.owner_token,
                **shell,
            )
        )

    async def finalize_turn(self, **outcome: Unpack[TurnOutcome]) -> bool:
        """Atomically commit this attempt and its assistant/session state."""
        return await outlast_outage_sync(
            partial(
                HarnessEngineRepository.finalize_owned_turn,
                self.run_id,
                self.owner_token,
                **outcome,
            )
        )

    async def finish(self) -> bool:
        """End the run with its stored answer and idle its session.

        Does nothing when it already ended. Returns False when another worker
        owns it: then nothing of it may be published here.
        """
        owned = await outlast_outage_sync(
            self.repository.finish_if_owner, self.run_id, self.owner_token
        )
        if not owned:
            self.fence.lost = True
        return owned

    async def is_current_owner(self) -> bool:
        """Fence engine callbacks after takeover or transition into closing."""
        return await outlast_outage_sync(
            self.repository.is_current_owner, self.run_id, self.owner_token
        )

    async def bind_runner_lease(self, lease_id: str, epoch: str) -> bool:
        """Persist runner lease identity before spawning the external process."""
        return await outlast_outage_sync(
            partial(
                self.repository.set_identity_if_owner,
                self.run_id,
                self.owner_token,
                lease_id=lease_id,
                lease_epoch=epoch,
            )
        )

    async def begin_close(self) -> bool:
        """Fence further writes before external-resource cleanup starts."""
        return await outlast_outage_sync(
            self.repository.begin_close_if_owner, self.run_id, self.owner_token
        )


class HarnessRunService:
    """Create runs and recover the ones whose owner is gone."""

    def __init__(
        self,
        *,
        repository: type[HarnessRunRepository] | None = None,
        heartbeat_grace: timedelta = timedelta(seconds=RUN_HEARTBEAT_GRACE_SECONDS),
    ) -> None:
        self.repository = repository or HarnessRunRepository
        self.heartbeat_grace = heartbeat_grace
        #: The execution worker of this process; None outside of one.
        self.worker_id: uuid.UUID | None = None
        #: Whether this process drives a run of the session right now.
        self.drives: Callable[[uuid.UUID], bool] = lambda _session_id: False

    def create_attempt(
        self,
        *,
        session_id: uuid.UUID,
        assistant_message_id: uuid.UUID,
        user_id: object | None = None,
        harness_id: str = "native",
    ) -> RunOwnership:
        """Create the durable run of an admitted turn, owned by this worker."""
        row = self.repository.create_attempt(
            session_id=session_id,
            assistant_message_id=assistant_message_id,
            user_id=user_id,
            harness_id=harness_id,
            worker_id=self.worker_id,
        )
        return RunOwnership(row, repository=self.repository)

    def _overdue(self) -> datetime:
        return timezone.now() - self.heartbeat_grace

    async def prepare_session(
        self, session_id: uuid.UUID, accessor: LeaseReleaser | None = None
    ) -> bool:
        """Recover an abandoned run of the session, or raise while it is driven.

        A run of this worker that it does not drive is left over from a cleanup
        that failed. A persisted runner lease must be released and confirmed
        before its assistant turn can be marked interrupted.
        """
        row = await sync_to_async(
            self.repository.get_open_for_session, thread_sensitive=True
        )(session_id)
        if row is None:
            return True
        abandoned = await sync_to_async(
            self.repository.is_abandoned, thread_sensitive=True
        )(row, by=self.worker_id, overdue=self._overdue())
        # Asked after the read: a run that this worker adopts meanwhile is driven
        # here before its row says that it is ours.
        if not abandoned or self.drives(session_id):
            raise ConflictError("Harness session already has an active run")
        await self.recover(row, accessor)
        return True

    async def recover(
        self,
        row: HarnessRun,
        accessor: LeaseReleaser | None,
        *,
        error: str = INTERRUPTED_ERROR,
    ) -> None:
        """Fence the run's former owner, stop its engine process and settle it.

        An answer that was not complete ends with *error*.
        """
        taken = await sync_to_async(
            self.repository.take_for_recovery, thread_sensitive=True
        )(row)
        if taken is None:
            raise ConflictError(_OWNERSHIP_CHANGED)
        if taken.lease_id is not None:
            await self._release_lease(taken, accessor)
        # No lease identity means the owner died before the pre-spawn binding
        # callback; a frozen one cannot bind any more, its token is gone.
        finalized = await sync_to_async(
            self.repository.finish_interrupted_after_cleanup, thread_sensitive=True
        )(taken.id, owner_token=taken.owner_token, error=error)
        if not finalized:
            raise ConflictError(_OWNERSHIP_CHANGED)

    @staticmethod
    async def _release_lease(row: HarnessRun, accessor: LeaseReleaser | None) -> None:
        """Release the dead worker's runner lease and require confirmation."""
        if accessor is None:
            raise ConflictError(_CLEANUP_PENDING)
        try:
            result = await accessor.desktop_action(
                "release",
                {
                    "lease_id": str(row.lease_id),
                    "epoch": row.lease_epoch,
                    "kind": "agent",
                    "owner_id": str(row.session_id),
                    "revision": 1,
                },
            )
        except Exception:
            # Keep the durable closing row so a later admission retries.
            log.warning(
                "harness_run_lease_release_failed", exc_info=True, secret_safe=True
            )
            raise ConflictError(_CLEANUP_PENDING) from None
        if not result.get("ok") or result.get("lease_state") not in {
            "released",
            "expired",
        }:
            raise ConflictError(_CLEANUP_PENDING)

    async def list_overdue(self) -> list[HarnessRun]:
        """Return the live runs that nobody renewed within the grace period."""
        return await sync_to_async(self.repository.list_overdue, thread_sensitive=True)(
            self._overdue()
        )

    async def list_ownerless(self) -> list[HarnessRun]:
        """Return the live runs whose worker ended or was given up."""
        return await sync_to_async(
            self.repository.list_ownerless, thread_sensitive=True
        )()

    async def recover_all(
        self,
        rows: Collection[HarnessRun],
        access: LeaseAccess,
        *,
        on_recovered: Callable[[uuid.UUID], object] | None = None,
    ) -> int:
        """Recover each run on its own; one that cannot be recovered yet stays."""
        recovered = 0
        for row in rows:
            try:
                accessor = (
                    await access(row.session_id) if row.lease_id is not None else None
                )
                await self.recover(row, accessor)
            except ConflictError:
                continue
            except Exception:
                # An offline runner/accessor must not starve unrelated attempts.
                log.exception(
                    "harness_run_recovery_deferred",
                    run_id=str(row.id),
                    secret_safe=True,
                )
                continue
            recovered += 1
            log.warning(
                "harness_run_recovered",
                run_id=str(row.id),
                session_id=str(row.session_id),
                worker_id=str(row.worker_id or ""),
            )
            if on_recovered is not None:
                await self._notify(on_recovered, row.id)
        return recovered

    @staticmethod
    async def _notify(
        on_recovered: Callable[[uuid.UUID], object], run_id: uuid.UUID
    ) -> None:
        try:
            result = on_recovered(run_id)
            if inspect.isawaitable(result):
                await result
        except Exception:
            log.exception(
                "harness_recovery_notification_failed",
                run_id=str(run_id),
                secret_safe=True,
            )
