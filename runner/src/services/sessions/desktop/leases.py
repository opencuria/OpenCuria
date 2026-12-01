"""Durable desktop leases: hold, release, expiry and physical end of guests."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from src.models import DesktopSession
from src.runtime.base import COMMAND_OUTPUT_LIMIT
from src.services.capture_fence import live_interaction

from .lease_store import DesktopLeaseStore
from .process import DESKTOP_DISPLAY, DESKTOP_XAUTHORITY_PATH, WorkspaceEndedEvidence
from .recordings import DesktopRecordings

logger = structlog.get_logger(__name__)


class DesktopLeases(DesktopRecordings):
    """Coordinate viewer and computer-use owners through the lease store."""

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
            not isinstance(evidence, WorkspaceEndedEvidence)
            or evidence.workspace_id != workspace_id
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
            for recording in await self.lease_store.unfinished_recordings(
                str(workspace_id)
            ):
                if recording["instance_id"] != instance_id:
                    continue
                waiter = self._recording_waiters.pop(recording["recording_id"], None)
                if waiter:
                    waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)
                # Detach local transport only; never signal or exec a guest
                # after the exact physical disposal has been confirmed.
                cached = self._recording_handles.pop(recording["recording_id"], None)
                if cached:
                    try:
                        await cached[0].process_detach(cached[1])
                    except Exception:
                        logger.exception(
                            "recording_local_detach_failed",
                            recording_id=recording["recording_id"],
                        )
                await self.lease_store.recording_state(
                    recording["recording_id"], "closed"
                )
            for row in rows:
                if row["instance_id"] == instance_id:
                    await self.lease_store.mark_closing(row["lease_id"])
                    await self.lease_store.finish(row["lease_id"], "expired")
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

    def binding(self) -> dict[str, Any]:
        """Return the runner-owned X11 binding without activating a display."""
        return {
            "ok": True,
            "display": DESKTOP_DISPLAY,
            "xauthority": DESKTOP_XAUTHORITY_PATH,
            "epoch": self.epoch,
            "lease_ttl_seconds": 180,
            "renew_interval_seconds": 45,
        }

    async def _lease_projection(self, workspace_id: uuid.UUID) -> dict[str, Any]:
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

    async def _check_unfinished_incarnations(self, workspace_id: uuid.UUID) -> None:
        """Fence fresh work until old runtime/runner owners are verified closed.

        Caller holds the desktop lock; this reads only durable metadata.
        """
        instance_id = self._get_cached(workspace_id).instance_id
        rows = await self.lease_store.list_unfinished(str(workspace_id))
        if any(
            r["state"] not in {"released", "expired"}
            and (r["epoch"] != self.epoch or r["instance_id"] != instance_id)
            for r in rows
        ):
            raise RuntimeError("Previous desktop incarnation cleanup pending; retry")
        recordings = await self.lease_store.unfinished_recordings(str(workspace_id))
        if any(
            r["workspace_id"] == str(workspace_id)
            and r["state"] != "closed"
            and (r["epoch"] != self.epoch or r["instance_id"] != instance_id)
            for r in recordings
        ):
            raise RuntimeError("Previous recording incarnation cleanup pending; retry")

    async def _instance_proven_stopped(
        self, workspace_id: uuid.UUID, instance_id: str
    ) -> bool:
        """Only explicit runtime status proves guest effects no longer exist."""
        try:
            status = await self._get_runtime(workspace_id).get_workspace_status(
                instance_id
            )
            return status.instance_id == instance_id and status.status in {
                "stopped",
                "exited",
                "dead",
                "removed",
            }
        except Exception:
            return False

    async def _lease_action(
        self, workspace_id: uuid.UUID, action: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if action == "binding":
            self._get_cached(workspace_id)
            return self.binding()
        lease_id = str(payload.get("lease_id") or "")
        if not lease_id:
            raise ValueError("lease_id is required")
        lock = await self._desktop_lock(workspace_id)
        if action == "release":
            return await self._release_lease(workspace_id, payload)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            row = await self.lease_store.get(lease_id)
            if row and row["workspace_id"] != str(workspace_id):
                raise ValueError("Desktop lease workspace mismatch")
            if action == "lease_status":
                result = {
                    **self.binding(),
                    **await self._lease_projection(workspace_id),
                    "lease_state": row["state"] if row else "unknown",
                    "revision": row["revision"] if row else None,
                    "lease_activated": bool(row and row["activated"]),
                    "lease_live": bool(
                        row
                        and row["epoch"] == self.epoch
                        and row["instance_id"]
                        == self._get_cached(workspace_id).instance_id
                        and row["state"] in {"reserved", "held"}
                        and row["expires_at"] > time.time()
                    ),
                }
                if payload.get("probe"):
                    result["active"] = await self._is_desktop_session_live(workspace_id)
                return result
            epoch = str(payload.get("epoch") or "")
            revision = payload.get("revision", 1)
            if epoch != self.epoch:
                raise ValueError("Stale runner epoch")
            if action == "renew":
                row = await self.lease_store.renew(lease_id, epoch, revision, 180)
            elif action == "unhold":
                if (
                    not row
                    or row["instance_id"] != self._get_cached(workspace_id).instance_id
                ):
                    raise ValueError("Unknown or stale desktop claim")
                for key in ("kind", "owner_id"):
                    if payload.get(key) != row[key]:
                        raise ValueError("Desktop lease identity mismatch")
                sequence = payload.get("activation_revision")
                row = await self.lease_store.activate(
                    lease_id, epoch, revision, sequence, active=False
                )
                summary = await self._lease_projection(workspace_id)
                if row["activated"] and summary["holder_count"] == 1:
                    session = self._desktop_sessions.setdefault(
                        workspace_id, DesktopSession(workspace_id, row["instance_id"])
                    )
                    await self._stop_desktop_process(
                        workspace_id, expected_session=session
                    )
                await self.lease_store.finish_unhold(lease_id, sequence)
                row = await self.lease_store.get(lease_id)
            else:
                await self._check_unfinished_incarnations(workspace_id)
                info = self._get_cached(workspace_id)
                row = await self.lease_store.reserve(
                    str(workspace_id),
                    info.instance_id,
                    lease_id,
                    str(payload.get("kind") or ""),
                    str(payload.get("owner_id") or ""),
                    epoch,
                    revision,
                    180,
                )
                if action == "hold":
                    # Persist activation BEFORE guest effects: cancellation or
                    # failed start must leave a protective owner for recovery.
                    row = await self.lease_store.activate(
                        lease_id, epoch, revision, payload.get("activation_revision")
                    )
                    try:
                        await self._ensure_desktop_process_locked(
                            workspace_id,
                            width=payload.get("desktop_width"),
                            height=payload.get("desktop_height"),
                        )
                        await self._verify_binding(workspace_id)
                    except BaseException:
                        await asyncio.shield(self.lease_store.mark_closing(lease_id))
                        raise
            return {
                **self.binding(),
                **await self._lease_projection(workspace_id),
                "lease_state": row["state"],
                "revision": row["revision"],
            }

    @live_interaction
    async def _release_lease(
        self,
        workspace_id: uuid.UUID,
        payload: dict[str, Any],
        *,
        terminal_state: str = "released",
    ) -> dict[str, Any]:
        lease_id = str(payload["lease_id"])
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            row = await self.lease_store.get(lease_id)
            if row is None:
                # A release arriving before a delayed reserve is still an
                # authoritative tombstone for that identity/revision.
                info = self._get_cached(workspace_id)
                row = await self.lease_store.reserve(
                    str(workspace_id),
                    info.instance_id,
                    lease_id,
                    str(payload.get("kind") or ""),
                    str(payload.get("owner_id") or ""),
                    str(payload.get("epoch") or self.epoch),
                    payload.get("revision", 1),
                    180,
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
                row = await self.lease_store.reserve(
                    row["workspace_id"],
                    row["instance_id"],
                    lease_id,
                    row["kind"],
                    row["owner_id"],
                    row["epoch"],
                    requested_revision,
                    180,
                )
            row = await self.lease_store.mark_closing(lease_id)
            if (
                row["kind"] != "agent"
                and row["activated"]
                and workspace_id not in self._desktop_sessions
                and row["instance_id"] == self._get_cached(workspace_id).instance_id
            ):
                # A protective owner is sufficient evidence to reconcile its
                # process incarnation. Do not require a successful guest exec
                # probe before runtime stopped-status proof can be consulted.
                self._desktop_sessions[workspace_id] = DesktopSession(
                    workspace_id, row["instance_id"]
                )
        # Agent leases own only their process streams; do not inspect runtime
        # status or infer authority over the workspace desktop during release.
        # Stream shutdown can acquire runtime/workspace locks: never await it
        # while holding the desktop lock. Closing forbids holds/renew/spawn.
        proven_stopped = False
        if row["kind"] != "agent":
            proven_stopped = await self._instance_proven_stopped(
                workspace_id, row["instance_id"]
            )
        closed = row["state"] in {"released", "expired"}
        if not closed:
            try:
                closed = await self.close_owner_streams(lease_id) or proven_stopped
                if closed and row["kind"] == "computeruse":
                    closed = await self._cleanup_lease_recordings(lease_id)

            except Exception:
                logger.exception("desktop_owner_cleanup_failed", lease_id=lease_id)
                closed = proven_stopped
                if closed and row["kind"] == "computeruse":
                    closed = await self._cleanup_lease_recordings(lease_id)
        async with lock:
            # Another release may have finished already. Higher viewer revisions
            # cannot replace a closing row until this cleanup completes.
            current = await self.lease_store.get(lease_id)
            if current["revision"] != row["revision"]:
                raise ValueError("Desktop lease changed during cleanup")
            summary = await self._lease_projection(workspace_id)
            stopped = proven_stopped
            session = self._desktop_sessions.get(workspace_id)
            if proven_stopped and session and session.instance_id == row["instance_id"]:
                self._desktop_sessions.pop(workspace_id, None)
                session = None
            current_instance = (
                self._get_cached(workspace_id).instance_id
                if row["kind"] != "agent"
                else row["instance_id"]
            )
            if (
                row["kind"] != "agent"
                and row["instance_id"] != current_instance
                and not proven_stopped
            ):
                closed = False
            if session and session.instance_id != row["instance_id"]:
                session = None  # Never stop a replacement guest's display.
            own_membership = (
                int(bool(row["activated"])) if row["kind"] != "agent" else 0
            )
            if (
                row["kind"] != "agent"
                and closed
                and summary["holder_count"] == own_membership
                and session is not None
            ):
                try:
                    await self._stop_desktop_process(
                        workspace_id,
                        expected_session=session,
                    )
                    stopped = self._desktop_sessions.get(workspace_id) is None
                except Exception:
                    closed = False
            if closed:
                await self.lease_store.finish(lease_id, terminal_state)
            summary = await self._lease_projection(workspace_id)
            row = await self.lease_store.get(lease_id)
            return {
                **self.binding(),
                **summary,
                "ok": closed,
                "lease_state": row["state"],
                "stopped": stopped,
                "process_alive": self._desktop_sessions.get(workspace_id) is not None,
            }

    async def maintenance_workspace_ids(self) -> list[uuid.UUID]:
        """Return workspaces with unfinished durable owners or recordings."""
        return [
            uuid.UUID(value)
            for value in await self.lease_store.unfinished_workspace_ids()
        ]

    async def maintain_workspace(self, workspace_id: uuid.UUID) -> None:
        """Reconcile one workspace without guest starts or global head-of-line waits.

        Bounded parallel owner cleanup and rotated admission keep a stuck owner
        from starving later owners when the interface's outer timeout cancels a
        tick. Duplicate overlapping ticks are harmless and skipped.
        """
        lock = self._maintenance_locks.setdefault(workspace_id, asyncio.Lock())
        if lock.locked():
            return
        async with lock:
            rows = await self.lease_store.list_unfinished(str(workspace_id))
            expired = {
                r["lease_id"]
                for r in await self.lease_store.list_expired(str(workspace_id))
            }
            if not rows and not await self.lease_store.unfinished_recordings(
                str(workspace_id)
            ):
                return
            instance = self._get_cached(workspace_id).instance_id
            releases = {
                r["lease_id"]: r
                for r in rows
                if r["lease_id"] in expired
                or r["epoch"] != self.epoch
                or r["instance_id"] != instance
            }
            recordings = await self.lease_store.unfinished_recordings(str(workspace_id))
            recording_owners = {
                r["lease_id"]
                for r in recordings
                if r["state"] == "closing"
                or (
                    self._recording_waiters.get(r["recording_id"]) is not None
                    and self._recording_waiters[r["recording_id"]].done()
                )
            }
            jobs = [
                (lease_id, releases.get(lease_id))
                for lease_id in sorted(set(releases) | recording_owners)
            ]
            if jobs:
                offset = self._maintenance_offsets.get(workspace_id, 0) % len(jobs)
                jobs = jobs[offset:] + jobs[:offset]
                self._maintenance_offsets[workspace_id] = offset + 8
                slots = asyncio.Semaphore(8)

                async def cleanup(lease_id: str, row: dict | None) -> None:
                    async with slots:
                        try:
                            operation = (
                                self._release_lease(
                                    workspace_id, row, terminal_state="expired"
                                )
                                if row
                                else self._cleanup_lease_recordings(lease_id)
                            )
                            await asyncio.wait_for(operation, timeout=8)
                        except Exception:
                            logger.exception(
                                "desktop_maintenance_owner_pending", lease_id=lease_id
                            )

                await asyncio.gather(*(cleanup(*job) for job in jobs))
            await self._lease_projection(workspace_id)

    @live_interaction
    async def release_workspace(self, workspace_id: uuid.UUID) -> None:
        """Attempt to close all durable owners before physical workspace disposal.

        Unconfirmed cleanup retains protective leases; workspace_ended finalizes
        them only after the runtime confirms the exact guest was stopped/removed.
        """
        for row in await self.lease_store.list_unfinished(str(workspace_id)):
            if row["state"] in {"reserved", "held", "closing"}:
                await self._release_lease(workspace_id, row)
