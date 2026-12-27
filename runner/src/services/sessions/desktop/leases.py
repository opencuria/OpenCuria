"""Durable desktop leases: hold, release, expiry and physical end of guests."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace

import structlog

from src.models import DesktopSession
from src.runtime.base import COMMAND_OUTPUT_LIMIT
from src.runtime.fencing import live_interaction
from src.runtime.json_values import JsonObject
from src.services.steady_clock import CLOCK

from .adoption import DesktopAdoption
from .cleanup_pauses import CleanupPauses
from .lease_store import DesktopLeaseStore, LeaseIntent, LeaseRow
from .process import (
    DESKTOP_DISPLAY,
    DESKTOP_XAUTHORITY_PATH,
    DesktopState,
    WorkspaceEndedEvidence,
)

logger = structlog.get_logger(__name__)

#: Seconds a reservation or renewal keeps a lease alive: long enough for a
#: restart of the backend or of the runner.
_LEASE_TTL = 420


@dataclass(frozen=True)
class _LeaseCall:
    """One lease action of the current runner epoch."""

    workspace_id: uuid.UUID
    lease_id: str
    epoch: str
    revision: int
    payload: JsonObject


@dataclass(frozen=True)
class _Release:
    """Progress of one owner release: whether it closed and the guest stopped."""

    workspace_id: uuid.UUID
    row: LeaseRow
    closed: bool
    stopped: bool


class DesktopLeases(DesktopAdoption):
    """Coordinate viewer and computer-use owners through the lease store."""

    async def _close_ended_recordings(
        self, workspace_id: uuid.UUID, instance_id: str
    ) -> None:
        """Close the recordings of an ended instance without guest execution."""
        for recording in await self.lease_store.unfinished_recordings(
            str(workspace_id)
        ):
            if recording["instance_id"] != instance_id:
                continue
            recording_id = recording["recording_id"]
            waiter = self._recording_waiters.pop(recording_id, None)
            if waiter:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
            # Detach local transport only; never signal or exec a guest
            # after the exact physical disposal has been confirmed.
            cached = self._recording_handles.pop(recording_id, None)
            if cached:
                try:
                    await cached[0].process_detach(cached[1])
                except Exception:
                    logger.exception(
                        "recording_local_detach_failed", recording_id=recording_id
                    )
            await self.lease_store.recording_state(recording_id, "closed")

    async def workspace_ended(
        self,
        workspace_id: uuid.UUID,
        instance_id: str,
        evidence: WorkspaceEndedEvidence,
    ) -> None:
        """Finalize only proven-dead physical owners, without guest execution.

        Lifecycle must confirm streams first, before losing registry metadata.
        Retain tombstones: the same logical workspace/viewer UUID can return.
        This internal coordinated operation deliberately has no capture decorator.
        """
        if (
            evidence.workspace_id != workspace_id
            or evidence.instance_id != instance_id
            or evidence.operation not in {"stop", "remove"}
            or not instance_id
        ):
            raise ValueError("Invalid physical workspace-ended evidence")
        info = self._get_cached(workspace_id)
        if info.instance_id != instance_id:
            raise ValueError("Workspace-ended evidence does not match registry")
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            rows = await self.lease_store.list_unfinished(str(workspace_id))
            await self._close_ended_recordings(workspace_id, instance_id)
            for row in rows:
                if row["instance_id"] == instance_id:
                    await self.lease_store.mark_closing(row["lease_id"])
                    await self.lease_store.finish(row["lease_id"], "expired")
            self._cleanup_pauses.pop(workspace_id, None)
            session = self._desktop_sessions.get(workspace_id)
            if session and session.instance_id == instance_id:
                self._desktop_sessions.pop(workspace_id, None)

    def configure_leases(
        self,
        lease_store: DesktopLeaseStore,
        epoch: str,
        close_owner_streams: Callable[[str], Awaitable[bool]],
    ) -> None:
        """Configure production durability before accepting workspace requests."""
        if self._desktop_sessions or self._recording_handles:
            raise RuntimeError("Desktop lease configuration requires idle manager")
        self._lease_store = lease_store
        self.epoch = epoch
        self.close_owner_streams = close_owner_streams
        self._desktop_generations = {
            uuid.UUID(workspace_id): generation
            for workspace_id, generation in lease_store.desktop_generations().items()
        }

    def binding(self) -> DesktopState:
        """Return the runner-owned X11 binding without activating a display."""
        return {
            "ok": True,
            "display": DESKTOP_DISPLAY,
            "xauthority": DESKTOP_XAUTHORITY_PATH,
            "epoch": self.epoch,
            "lease_ttl_seconds": _LEASE_TTL,
            "renew_interval_seconds": 45,
        }

    async def _lease_projection(self, workspace_id: uuid.UUID) -> DesktopState:
        rows = await self.lease_store.list_unfinished(str(workspace_id))
        held = [row for row in rows if row["activated"]]
        session = self._desktop_sessions.get(workspace_id)
        viewer = any(row["kind"] == "viewer" for row in held)
        runs = {row["owner_id"] for row in held if row["kind"] == "computeruse"}
        mcp = any(row["kind"] == "mcp" for row in held)
        if session is not None:
            session.viewer_held = viewer
            session.computeruse_run_ids = runs
            session.mcp_active = mcp
            session.holder_count = len(held)
        return {
            "viewer": viewer,
            "viewer_held": viewer,
            "computer_use": bool(runs),
            "computer_use_active": bool(runs),
            "mcp": mcp,
            "mcp_active": mcp,
            "holder_count": len(held),
            "active": session is not None,
            "generation": self.get_desktop_generation(workspace_id),
            "epoch": self.epoch,
        }

    async def _verify_binding(self, workspace_id: uuid.UUID) -> None:
        if (runtime := await self._qemu_display(workspace_id)) is not None:
            if not await self._probe_qemu_display(runtime, workspace_id):
                raise RuntimeError(
                    "Desktop binding verification failed: display unavailable"
                )
            return
        # XOpenDisplay performs an actual authenticated X11 handshake. ctypes
        # uses the guest's libX11, with no Python package dependency.
        code = (
            "import ctypes,ctypes.util,socket; "
            "x=ctypes.CDLL(ctypes.util.find_library('X11') or 'libX11.so.6'); "
            "x.XOpenDisplay.argtypes=[ctypes.c_char_p]; "
            "x.XOpenDisplay.restype=ctypes.c_void_p; "
            "x.XCloseDisplay.argtypes=[ctypes.c_void_p]; "
            "d=x.XOpenDisplay(b':1'); assert d, 'X11 binding unavailable'; "
            "x.XCloseDisplay(d); "
            "s=socket.create_connection(('127.0.0.1',6901),2); s.close()"
        )
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        rc, output = await runtime.exec_command_wait(
            info.instance_id,
            ["python3", "-c", code],
            env=self._desktop_env(),
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if rc != 0:
            raise RuntimeError(f"Desktop binding verification failed: {output}")

    async def _lease_status(
        self, workspace_id: uuid.UUID, row: LeaseRow | None, payload: JsonObject
    ) -> DesktopState:
        """Describe a lease and the workspace's desktop holders."""
        live = bool(
            row
            and row["epoch"] == self.epoch
            and row["instance_id"] == self._get_cached(workspace_id).instance_id
            and row["state"] in {"reserved", "held"}
            and row["expires_at"] > CLOCK.now()
        )
        result: DesktopState = {
            **self.binding(),
            **await self._lease_projection(workspace_id),
            "lease_state": row["state"] if row else "unknown",
            "revision": row["revision"] if row else None,
            "lease_activated": bool(row and row["activated"]),
            "lease_live": live,
        }
        if payload.get("probe"):
            result["active"] = await self._is_desktop_session_live(workspace_id)
        return result

    async def _unhold(self, call: _LeaseCall, row: LeaseRow | None) -> LeaseRow | None:
        """End a managed claim's protective hold; stop the desktop if it was last."""
        workspace_id, payload = call.workspace_id, call.payload
        if not row or row["instance_id"] != self._get_cached(workspace_id).instance_id:
            raise ValueError("Unknown or stale desktop claim")
        for key in ("kind", "owner_id"):
            if payload.get(key) != row[key]:
                raise ValueError("Desktop lease identity mismatch")
        sequence = payload.get("activation_revision")
        row = await self.lease_store.activate(
            call.lease_id, call.epoch, call.revision, sequence, active=False
        )
        summary = await self._lease_projection(workspace_id)
        if row["activated"] and summary["holder_count"] == 1:
            session = self._desktop_sessions.setdefault(
                workspace_id, DesktopSession(workspace_id, row["instance_id"])
            )
            await self._stop_desktop_process(workspace_id, expected_session=session)
        await self.lease_store.finish_unhold(call.lease_id, int(sequence or 0))
        return await self.lease_store.get(call.lease_id)

    async def _reserve_or_hold(self, call: _LeaseCall, *, hold: bool) -> LeaseRow:
        """Reserve the lease; a hold also activates it and starts the desktop."""
        workspace_id, payload = call.workspace_id, call.payload
        # Somebody waits for the desktop: what is left over ends without a pause.
        self._cleanup_pauses.pop(workspace_id, None)
        await self._check_unfinished_incarnations(workspace_id)
        info = self._get_cached(workspace_id)
        row = await self.lease_store.reserve(
            LeaseIntent(
                workspace_id=str(workspace_id),
                instance_id=info.instance_id,
                lease_id=call.lease_id,
                kind=str(payload.get("kind") or ""),
                owner_id=str(payload.get("owner_id") or ""),
                epoch=call.epoch,
                revision=call.revision,
            ),
            _LEASE_TTL,
        )
        if not hold:
            return row
        if await self._qemu_display(workspace_id) is None:
            token = await self._get_runtime(workspace_id).probe_managed_token(
                info.instance_id
            )
            await self.lease_store.bind_boot(call.lease_id, token)
        # Persist activation BEFORE guest effects: cancellation or failed start
        # must leave a protective owner for recovery.
        row = await self.lease_store.activate(
            call.lease_id, call.epoch, call.revision, payload.get("activation_revision")
        )
        try:
            await self._ensure_desktop_process_locked(
                workspace_id,
                width=payload.get("desktop_width"),
                height=payload.get("desktop_height"),
            )
            await self._verify_binding(workspace_id)
        except BaseException:
            await asyncio.shield(self.lease_store.mark_closing(call.lease_id))
            raise
        return row

    async def _lease_action(
        self, workspace_id: uuid.UUID, action: str, payload: JsonObject
    ) -> DesktopState:
        if action == "binding":
            self._get_cached(workspace_id)
            return self.binding()
        lease_id = str(payload.get("lease_id") or "")
        if not lease_id:
            raise ValueError("lease_id is required")
        if action == "release":
            return await self._release_lease(workspace_id, payload)
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            row = await self.lease_store.get(lease_id)
            if row and row["workspace_id"] != str(workspace_id):
                raise ValueError("Desktop lease workspace mismatch")
            if action == "lease_status":
                return await self._lease_status(workspace_id, row, payload)
            call = _LeaseCall(
                workspace_id,
                lease_id,
                str(payload.get("epoch") or ""),
                payload.get("revision", 1),
                payload,
            )
            if call.epoch != self.epoch:
                raise ValueError("Stale runner epoch")
            if action == "renew":
                row = await self.lease_store.renew(
                    lease_id, call.epoch, call.revision, _LEASE_TTL
                )
            elif action == "unhold":
                row = await self._unhold(call, row)
            else:
                row = await self._reserve_or_hold(call, hold=action == "hold")
            return {
                **self.binding(),
                **await self._lease_projection(workspace_id),
                "lease_state": row["state"] if row else "unknown",
                "revision": row["revision"] if row else None,
            }

    async def _closing_row(
        self, workspace_id: uuid.UUID, payload: JsonObject
    ) -> LeaseRow:
        """Fence a lease as closing (reserving a tombstone first if unknown).

        Caller holds the desktop lock.
        """
        lease_id = str(payload["lease_id"])
        row = await self.lease_store.get(lease_id)
        if row is None:
            # A release arriving before a delayed reserve is still an
            # authoritative tombstone for that identity/revision.
            info = self._get_cached(workspace_id)
            row = await self.lease_store.reserve(
                LeaseIntent(
                    workspace_id=str(workspace_id),
                    instance_id=info.instance_id,
                    lease_id=lease_id,
                    kind=str(payload.get("kind") or ""),
                    owner_id=str(payload.get("owner_id") or ""),
                    epoch=str(payload.get("epoch") or self.epoch),
                    revision=payload.get("revision", 1),
                ),
                _LEASE_TTL,
            )
        if row["workspace_id"] != str(workspace_id):
            raise ValueError("Desktop lease workspace mismatch")
        for key in ("kind", "owner_id"):
            if key in payload and payload[key] != row[key]:
                raise ValueError("Desktop lease identity mismatch")
        requested_revision = payload.get("revision", row["revision"])
        if requested_revision != row["revision"]:
            if (
                row["kind"] != "viewer"
                or not isinstance(requested_revision, int)
                or requested_revision <= row["revision"]
            ):
                raise ValueError("Stale desktop lease revision")
            await self.lease_store.reserve(
                LeaseIntent(
                    workspace_id=row["workspace_id"],
                    instance_id=row["instance_id"],
                    lease_id=lease_id,
                    kind=row["kind"],
                    owner_id=row["owner_id"],
                    epoch=row["epoch"],
                    revision=requested_revision,
                ),
                _LEASE_TTL,
            )
        return await self.lease_store.mark_closing(lease_id)

    def _track_protective_owner(self, workspace_id: uuid.UUID, row: LeaseRow) -> None:
        """Track the desktop of an activated owner so its stop can be verified.

        A protective owner is sufficient evidence to reconcile its process
        incarnation. Do not require a successful guest exec probe before
        runtime stopped-status proof can be consulted.
        """
        if (
            row["kind"] != "agent"
            and row["activated"]
            and workspace_id not in self._desktop_sessions
            and row["instance_id"] == self._get_cached(workspace_id).instance_id
        ):
            self._desktop_sessions[workspace_id] = DesktopSession(
                workspace_id, row["instance_id"]
            )

    async def _close_owner(self, row: LeaseRow, *, proven_stopped: bool) -> bool:
        """Close the owner's streams (and recordings); return whether it is closed.

        A failed stream shutdown counts as closed only when the runtime proved
        the guest stopped; the failure is logged.
        """
        lease_id = row["lease_id"]
        if row["state"] in {"released", "expired"}:
            return True
        recordings = row["kind"] == "computeruse"
        try:
            closed = await self.close_owner_streams(lease_id) or proven_stopped
            if closed and recordings:
                closed = await self._cleanup_lease_recordings(lease_id)
        except Exception:
            logger.exception("desktop_owner_cleanup_failed", lease_id=lease_id)
            closed = proven_stopped
            if closed and recordings:
                closed = await self._cleanup_lease_recordings(lease_id)
        return closed

    async def _stop_last_desktop(
        self, release: _Release, session: DesktopSession | None
    ) -> _Release:
        """Stop the desktop when this owner was its last holder."""
        row = release.row
        summary = await self._lease_projection(release.workspace_id)
        own_membership = int(bool(row["activated"])) if row["kind"] != "agent" else 0
        if (
            row["kind"] == "agent"
            or not release.closed
            or summary["holder_count"] != own_membership
            or session is None
        ):
            return release
        try:
            await self._stop_desktop_process(
                release.workspace_id, expected_session=session
            )
        except Exception:
            logger.warning(
                "desktop_release_stop_unverified",
                lease_id=row["lease_id"],
                exc_info=True,
            )
            return replace(release, closed=False)
        stopped = self._desktop_sessions.get(release.workspace_id) is None
        return replace(release, stopped=stopped)

    async def _finish_release(
        self, release: _Release, terminal_state: str
    ) -> DesktopState:
        """Finish a closed owner and stop its desktop. Caller holds the lock."""
        workspace_id, row = release.workspace_id, release.row
        # Another release may have finished already. Higher viewer revisions
        # cannot replace a closing row until this cleanup completes.
        current = await self.lease_store.get(row["lease_id"])
        if current is None or current["revision"] != row["revision"]:
            raise ValueError("Desktop lease changed during cleanup")
        session = self._desktop_sessions.get(workspace_id)
        if release.stopped and session and session.instance_id == row["instance_id"]:
            self._desktop_sessions.pop(workspace_id, None)
            session = None
        if row["kind"] != "agent":
            current_instance = self._get_cached(workspace_id).instance_id
            if row["instance_id"] != current_instance and not release.stopped:
                release = replace(release, closed=False)
        if session and session.instance_id != row["instance_id"]:
            session = None  # Never stop a replacement guest's display.
        release = await self._stop_last_desktop(release, session)
        if release.closed:
            await self.lease_store.finish(row["lease_id"], terminal_state)
        summary = await self._lease_projection(workspace_id)
        final = await self.lease_store.get(row["lease_id"])
        return {
            **self.binding(),
            **summary,
            "ok": release.closed,
            "lease_state": final["state"] if final else "unknown",
            "stopped": release.stopped,
            "process_alive": self._desktop_sessions.get(workspace_id) is not None,
        }

    @live_interaction
    async def _release_lease(
        self,
        workspace_id: uuid.UUID,
        payload: JsonObject,
        *,
        terminal_state: str = "released",
    ) -> DesktopState:
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            row = await self._closing_row(workspace_id, payload)
            self._track_protective_owner(workspace_id, row)
        # Agent leases own only their process streams; do not inspect runtime
        # status or infer authority over the workspace desktop during release.
        # Stream shutdown can acquire runtime/workspace locks: never await it
        # while holding the desktop lock. Closing forbids holds/renew/spawn.
        proven_stopped = row["kind"] != "agent" and await self._instance_proven_stopped(
            workspace_id, row["instance_id"]
        )
        closed = await self._close_owner(row, proven_stopped=proven_stopped)
        async with lock:
            return await self._finish_release(
                _Release(workspace_id, row, closed=closed, stopped=proven_stopped),
                terminal_state,
            )

    async def maintenance_workspace_ids(self) -> list[uuid.UUID]:
        """Return workspaces with unfinished durable owners or recordings."""
        return [
            uuid.UUID(value)
            for value in await self.lease_store.unfinished_workspace_ids()
        ]

    async def maintain_workspace(self, workspace_id: uuid.UUID) -> None:
        """Reconcile one workspace without guest starts or global head-of-line waits.

        Bounded parallel cleanup of the owners that wait longest keeps a stuck
        owner from starving others when the interface's outer timeout cancels a
        tick. Duplicate overlapping ticks are harmless and skipped.
        """
        lock = self._maintenance_locks.setdefault(workspace_id, asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            await self._adopt_leases(workspace_id)
            rows = await self.lease_store.list_unfinished(str(workspace_id))
            recordings = await self.lease_store.unfinished_recordings(str(workspace_id))
            if not rows and not recordings:
                return
            releases = await self._overdue_leases(workspace_id, rows)
            recording_owners = {
                r["lease_id"]
                for r in recordings
                if r["state"] == "closing"
                or (
                    self._recording_waiters.get(r["recording_id"]) is not None
                    and self._recording_waiters[r["recording_id"]].done()
                )
            }
            pauses = self._cleanup_pauses.setdefault(workspace_id, CleanupPauses())
            slots = asyncio.Semaphore(8)

            async def cleanup(lease_id: str) -> None:
                async with slots:
                    pauses.begin(lease_id)
                    await self._clean_up_owner(
                        workspace_id, lease_id, releases.get(lease_id)
                    )

            due = pauses.due(releases.keys() | recording_owners)
            await asyncio.gather(*(cleanup(lease_id) for lease_id in due))
            await self._lease_projection(workspace_id)

    async def _overdue_leases(
        self, workspace_id: uuid.UUID, rows: list[LeaseRow]
    ) -> dict[str, LeaseRow]:
        """Return the unfinished leases that have to end, by their id."""
        instance = self._get_cached(workspace_id).instance_id
        expired = {
            r["lease_id"]
            for r in await self.lease_store.list_expired(str(workspace_id))
        }
        return {
            r["lease_id"]: r
            for r in rows
            if r["lease_id"] in expired
            or r["epoch"] != self.epoch
            or r["instance_id"] != instance
        }

    async def _clean_up_owner(
        self, workspace_id: uuid.UUID, lease_id: str, row: LeaseRow | None
    ) -> None:
        """End one overdue lease, or only what is left of its recordings."""
        operation = (
            self._release_lease(workspace_id, row, terminal_state="expired")
            if row
            else self._cleanup_lease_recordings(lease_id)
        )
        try:
            await asyncio.wait_for(operation, timeout=8)
        except Exception:
            logger.exception("desktop_maintenance_owner_pending", lease_id=lease_id)

    @live_interaction
    async def release_workspace(self, workspace_id: uuid.UUID) -> None:
        """Attempt to close all durable owners before physical workspace disposal.

        Unconfirmed cleanup retains protective leases; workspace_ended finalizes
        them only after the runtime confirms the exact guest was stopped/removed.
        """
        for row in await self.lease_store.list_unfinished(str(workspace_id)):
            if row["state"] in {"reserved", "held", "closing"}:
                await self._release_lease(workspace_id, row)
