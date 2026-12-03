"""Ownership heartbeat and conservative recovery for external engine runs."""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import Callable
from datetime import timedelta
from typing import Any, NotRequired, Protocol, TypedDict, Unpack

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.models.engine_runs import HarnessRun, HarnessRunStatus
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.engine_transcripts import HarnessEngineRepository
from common.exceptions import ConflictError

RUN_HEARTBEAT_SECONDS = 30
RUN_HEARTBEAT_GRACE_SECONDS = 240
log = structlog.get_logger(__name__)


class TurnOutcome(TypedDict):
    """How an owned attempt ends: run status, assistant turn and session totals."""

    status: str
    finish: str
    error: NotRequired[str]
    assistant_content: NotRequired[str | None]
    engine_meta: NotRequired[dict[str, Any] | None]
    session_usage: NotRequired[dict[str, int] | None]
    session_cost: NotRequired[float]
    tail_remainder: NotRequired[str]
    engine_state_updates: NotRequired[dict[str, Any] | None]


class LeaseReleaser(Protocol):
    """The runner call that releases a dead worker's agent lease."""

    async def desktop_action(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run one runner desktop lease action."""
        ...


_CLEANUP_PENDING = "Previous engine process cleanup is pending"


class RunOwnership:
    """One worker's fenced authority to publish an external engine attempt."""

    def __init__(
        self,
        run: HarnessRun,
        *,
        repository: type[HarnessRunRepository] | None = None,
    ) -> None:
        self.run_id = run.id
        self.owner_token = run.owner_token
        self.repository = repository or HarnessRunRepository
        self._heartbeat_task: asyncio.Task[None] | None = None

    async def start(self) -> bool:
        """Claim the new attempt's starting row as running."""
        return await sync_to_async(
            self.repository.start_if_owner, thread_sensitive=True
        )(self.run_id, self.owner_token)

    async def is_owner_for_finalization(self) -> bool:
        """Retain settlement authority after this owner's closing transition."""
        return await sync_to_async(
            self.repository.is_owner_for_finalization, thread_sensitive=True
        )(self.run_id, self.owner_token)

    async def settle_shell(
        self,
        *,
        finish: str,
        error: str,
        assistant_content: str | None = None,
        engine_meta: dict[str, Any] | None = None,
    ) -> bool:
        """Persist a fenced terminal-looking shell without releasing admission."""
        return await sync_to_async(
            HarnessEngineRepository.settle_owned_shell,
            thread_sensitive=True,
        )(
            self.run_id,
            self.owner_token,
            finish=finish,
            error=error,
            assistant_content=assistant_content,
            engine_meta=engine_meta,
        )

    async def finalize_turn(self, **outcome: Unpack[TurnOutcome]) -> bool:
        """Atomically commit this attempt and its assistant/session state."""
        return await sync_to_async(
            HarnessEngineRepository.finalize_owned_turn,
            thread_sensitive=True,
        )(self.run_id, self.owner_token, **outcome)

    async def touch(self) -> bool:
        """Refresh ownership only while this attempt remains writable."""
        return await sync_to_async(
            self.repository.touch_if_owner, thread_sensitive=True
        )(self.run_id, self.owner_token)

    async def is_current_owner(self) -> bool:
        """Fence engine callbacks after takeover or transition into closing."""
        return await sync_to_async(
            self.repository.is_current_owner, thread_sensitive=True
        )(self.run_id, self.owner_token)

    async def bind_runner_lease(self, lease_id: str, epoch: str) -> bool:
        """Persist runner lease identity before spawning the external process."""
        return await sync_to_async(
            self.repository.set_identity_if_owner, thread_sensitive=True
        )(
            self.run_id,
            self.owner_token,
            lease_id=lease_id,
            lease_epoch=epoch,
        )

    async def begin_close(self) -> bool:
        """Fence further writes before external-resource cleanup starts."""
        return await sync_to_async(
            self.repository.begin_close_if_owner, thread_sensitive=True
        )(self.run_id, self.owner_token)

    def start_heartbeat(
        self,
        *,
        on_lost: Callable[[], Any] | None = None,
        interval: float = RUN_HEARTBEAT_SECONDS,
    ) -> asyncio.Task[None]:
        """Keep a live attempt durable; optional callback should cancel worker."""
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return self._heartbeat_task
        self._heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(on_lost=on_lost, interval=interval),
            name=f"harness-run-heartbeat-{self.run_id}",
        )
        return self._heartbeat_task

    async def _heartbeat_loop(
        self, *, on_lost: Callable[[], Any] | None, interval: float
    ) -> None:
        while True:
            await asyncio.sleep(interval)
            if await self.touch():
                continue
            if on_lost is not None:
                result = on_lost()
                if asyncio.iscoroutine(result):
                    await result
            return

    async def stop_heartbeat(self) -> None:
        """Stop and join this attempt's heartbeat task."""
        task, self._heartbeat_task = self._heartbeat_task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class HarnessRunService:
    """Create attempts and recover stale workers without assuming they died."""

    def __init__(
        self,
        *,
        repository: type[HarnessRunRepository] | None = None,
        heartbeat_grace: timedelta = timedelta(seconds=RUN_HEARTBEAT_GRACE_SECONDS),
    ) -> None:
        self.repository = repository or HarnessRunRepository
        self.heartbeat_grace = heartbeat_grace

    def create_attempt(
        self,
        *,
        session_id: uuid.UUID,
        assistant_message_id: uuid.UUID,
        user_id: object | None = None,
        harness_id: str = "claude",
    ) -> RunOwnership:
        """Create a durable attempt after session/message admission succeeds."""
        row = self.repository.create_attempt(
            session_id=session_id,
            assistant_message_id=assistant_message_id,
            user_id=user_id,
            harness_id=harness_id,
        )
        return RunOwnership(row, repository=self.repository)

    async def prepare_session(
        self, session_id: uuid.UUID, accessor: LeaseReleaser | None = None
    ) -> bool:
        """Recover a stale attempt or raise while a process may still be live.

        An in-memory task map is deliberately not consulted: its absence says
        nothing about a remote worker. A persisted runner lease must be released
        and confirmed before its assistant turn can be marked interrupted.
        """
        row = await sync_to_async(
            self.repository.get_open_for_session, thread_sensitive=True
        )(session_id)
        if row is None:
            return True
        row = await self._fence_stale(row)
        if row.lease_id is not None:
            await self._release_lease(row, session_id, accessor)
        # No lease identity means the owner died before the pre-spawn binding
        # callback; grace exceeds the runner's lease TTL, so no engine child can
        # still be authorized. Do not invent a local task-death signal.

        finalized = await sync_to_async(
            self.repository.finish_interrupted_after_cleanup, thread_sensitive=True
        )(row.id, owner_token=row.owner_token)
        if not finalized:
            raise ConflictError("Harness session run ownership changed")
        return True

    async def _fence_stale(self, row: HarnessRun) -> HarnessRun:
        """Move a stale attempt to closing and return it with its recovery token."""
        cutoff = timezone.now() - self.heartbeat_grace
        stale = row.status == HarnessRunStatus.CLOSING or row.heartbeat_at <= cutoff
        if not stale:
            raise ConflictError("Harness session already has an active run")

        if row.status != HarnessRunStatus.CLOSING:
            fenced = await sync_to_async(
                self.repository.begin_close_if_stale, thread_sensitive=True
            )(row.id, cutoff=cutoff, owner_token=row.owner_token)
            if not fenced:
                raise ConflictError("Harness session run ownership changed")
        else:
            await sync_to_async(self.repository.ensure_closing, thread_sensitive=True)(
                row.id
            )
        # Stale recovery rotates the token; use it only for the recovery
        # transaction, never for the original worker.
        current = await sync_to_async(self.repository.get_by_id, thread_sensitive=True)(
            row.id
        )
        if current is None or current.status != HarnessRunStatus.CLOSING:
            raise ConflictError("Harness session run ownership changed")
        return current

    @staticmethod
    async def _release_lease(
        row: HarnessRun, session_id: uuid.UUID, accessor: LeaseReleaser | None
    ) -> None:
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
                    "owner_id": str(session_id),
                    "revision": 1,
                },
            )
        except Exception:
            # Keep the durable closing row so a later admission retries.
            log.warning("harness_run_lease_release_failed", exc_info=True)
            raise ConflictError(_CLEANUP_PENDING) from None
        if not result.get("ok") or result.get("lease_state") not in {
            "released",
            "expired",
        }:
            raise ConflictError(_CLEANUP_PENDING)

    async def sweep_stale(
        self,
        accessor_for_session: Callable[[uuid.UUID], Any],
        *,
        on_recovered: Callable[[uuid.UUID], Any] | None = None,
    ) -> int:
        """Best-effort bounded recovery entrypoint usable by a maintenance job."""
        rows = await sync_to_async(self.repository.list_open, thread_sensitive=True)()
        recovered = 0
        for row in rows:
            # Unlike explicit admission recovery, maintenance must not race a
            # healthy owner's finally block while it is releasing its lease.
            if row.heartbeat_at > timezone.now() - self.heartbeat_grace:
                continue
            try:
                accessor = None
                if row.lease_id is not None:
                    accessor = accessor_for_session(row.session_id)
                    if asyncio.iscoroutine(accessor):
                        accessor = await accessor
                await self.prepare_session(row.session_id, accessor)
            except ConflictError:
                continue
            except Exception:
                # An offline runner/accessor must not starve unrelated attempts.
                log.exception("harness_run_recovery_deferred", run_id=str(row.id))
                continue
            recovered += 1
            if on_recovered is not None:
                try:
                    result = on_recovered(row.id)
                    if asyncio.iscoroutine(result):
                        await result
                except Exception:
                    log.exception(
                        "harness_recovery_notification_failed", run_id=str(row.id)
                    )
        return recovered
