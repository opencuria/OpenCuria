"""Computer-use screen recordings owned by desktop leases."""

from __future__ import annotations

import asyncio
import os
import shlex
import uuid

import structlog

from src.runtime.base import ProcessHandle, RuntimeBackend
from src.runtime.guest_paths import guest_control_path
from src.runtime.json_values import JsonObject
from src.runtime.managed_process import (
    ProcessGoneError,
    ProcessLaunch,
    validate_guest_token,
)
from src.services.steady_clock import CLOCK
from src.services.workspace_helpers import sanitize_path as _sanitize_path

from .lease_store import LeaseRow
from .process import DESKTOP_DISPLAY, DesktopProcesses

logger = structlog.get_logger(__name__)


COMPUTER_USE_RECORD_DIR = "/workspace/.opencuria/computeruse"


def _control_path(recording_id: str) -> str:
    """Return the guest's control directory of a recording."""
    return guest_control_path(f"recording:{recording_id}")


class DesktopRecordings(DesktopProcesses):
    """Start, stop and clean up recordings tied to lease owners."""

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
        except Exception:
            # Any lookup or transport failure is no proof of a stopped guest.
            logger.debug("desktop_instance_status_unknown", exc_info=True)
            return False
        return status.instance_id == instance_id and status.is_off

    async def _recording_owner(
        self, workspace_id: uuid.UUID, payload: JsonObject
    ) -> LeaseRow:
        run_id = self._sanitize_run_id(str(payload.get("run_id", "")))
        rows = await self.lease_store.list_workspace(str(workspace_id))
        matches = [
            r
            for r in rows
            if r["kind"] == "computeruse"
            and r["owner_id"] == run_id
            and (not payload.get("lease_id") or r["lease_id"] == payload["lease_id"])
        ]
        if len(matches) != 1:
            raise ValueError("Recording requires an unambiguous computeruse lease")
        return matches[0]

    def _owner_live(self, owner: LeaseRow | None) -> bool:
        """Whether a recording owner is a live lease of this runner epoch."""
        return bool(
            owner
            and owner["epoch"] == self.epoch
            and owner["state"] in {"reserved", "held"}
            and owner["expires_at"] > CLOCK.now()
        )

    async def _managed_record_start(
        self, workspace_id: uuid.UUID, payload: JsonObject
    ) -> JsonObject:
        if await self._qemu_display(workspace_id) is not None:
            raise ValueError("Desktop recording is not available for this workspace")
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            await self._check_unfinished_incarnations(workspace_id)
            owner = await self._recording_owner(workspace_id, payload)
            if not self._owner_live(owner):
                raise ValueError("Recording owner has ended")
            existing = await self.lease_store.recordings(owner["lease_id"])
            if payload.get("path"):
                existing = [r for r in existing if r["path"] == payload["path"]]
            if existing:
                # A start of the runner's last process may not have come about.
                await self._adopt_recording(existing[0])
                row = next(
                    each
                    for each in await self.lease_store.recordings(owner["lease_id"])
                    if each["recording_id"] == existing[0]["recording_id"]
                )
                if row["state"] != "starting":
                    raise ValueError("Recording attempt ended")
                # ACK loss is idempotent, never a second guest launch.
                return {"ok": True, "path": row["path"], "run_id": owner["owner_id"]}
            record_path = _sanitize_path(
                str(
                    payload.get("path")
                    or f"{COMPUTER_USE_RECORD_DIR}/{owner['owner_id']}/session.mp4"
                )
            )
            width, height = await self._get_desktop_geometry(workspace_id)
            runtime = self._get_runtime(workspace_id)
            guest_token = validate_guest_token(
                await runtime.probe_managed_token(owner["instance_id"])
            )
            # The probe awaits external I/O: durable ownership may have ended
            # even though this manager still holds the desktop serialization lock.
            fresh = await self.lease_store.get(owner["lease_id"])
            if (
                not fresh
                or not self._owner_live(fresh)
                or fresh["instance_id"] != owner["instance_id"]
                or self._get_cached(workspace_id).instance_id != owner["instance_id"]
            ):
                raise ValueError("Recording owner ended during guest token probe")
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            recording_id = str(uuid.uuid4())
            control_path = _control_path(recording_id)
            row: LeaseRow = {
                "recording_id": recording_id,
                "lease_id": owner["lease_id"],
                "workspace_id": str(workspace_id),
                "instance_id": owner["instance_id"],
                "owner_id": owner["owner_id"],
                "epoch": self.epoch,
                "control_path": control_path,
                "path": record_path,
                "state": "starting",
                "guest_token": guest_token,
            }
            await self.lease_store.reserve_recording(row)
            runtime = self._get_runtime(workspace_id)
            # Redirect both streams rather than creating growing runner log buffers.
            # exec preserves the supervisor-anchored process group.
            command = (
                f"mkdir -p {shlex.quote(os.path.dirname(record_path))} && "
                f"exec ffmpeg -nostdin -hide_banner -loglevel error -y "
                f"-f x11grab -video_size {width}x{height} -framerate 10 "
                f"-draw_mouse 1 -i {DESKTOP_DISPLAY} -c:v libx264 "
                f"-preset ultrafast -pix_fmt yuv420p {shlex.quote(record_path)} "
                "</dev/null >/dev/null 2>&1"
            )
            try:
                handle = await runtime.spawn_process(
                    owner["instance_id"],
                    ProcessLaunch(
                        command=["sh", "-lc", command],
                        workdir="/workspace",
                        env=self._desktop_env(),
                        control_path=control_path,
                        expected_token=guest_token,
                    ),
                )
                self._watch_recording(recording_id, runtime, handle)
            except BaseException:
                await asyncio.shield(
                    self.lease_store.recording_state(recording_id, "closing")
                )
                raise
            return {"ok": True, "path": record_path, "run_id": owner["owner_id"]}

    def _watch_recording(
        self, recording_id: str, runtime: RuntimeBackend, handle: ProcessHandle
    ) -> None:
        """Note when the recording ends."""
        self._recording_handles[recording_id] = (runtime, handle)
        self._recording_waiters[recording_id] = asyncio.create_task(
            self._wait_recording_exit(runtime, handle)
        )

    async def _adopt_recording(self, row: LeaseRow) -> None:
        """Watch a recording that runs on; one that does not has ended.

        Caller holds the desktop lock.
        """
        recording_id = row["recording_id"]
        if row["state"] != "starting" or recording_id in self._recording_handles:
            return
        runtime = self._get_runtime(uuid.UUID(row["workspace_id"]))
        try:
            handle = await runtime.attach_process(
                row["instance_id"], row["control_path"]
            )
        except ProcessGoneError:
            await self.lease_store.recording_state(recording_id, "closing")
            return
        self._watch_recording(recording_id, runtime, handle)

    async def _wait_recording_exit(
        self, runtime: RuntimeBackend, handle: ProcessHandle
    ) -> int:
        """Monitor without mistaking unknown/transport status for guest exit."""
        while True:
            code = await runtime.process_wait(handle)
            if code is not None:
                return code
            await asyncio.sleep(15)

    async def _cleanup_lease_recordings(self, lease_id: str) -> bool:
        """Fence late recorder launches and verify anchored groups, even after crash."""
        closed = True
        for row in await self.lease_store.recordings(lease_id):
            if row["state"] == "closed":
                continue
            await self.lease_store.recording_state(row["recording_id"], "closing")
            try:
                runtime = self._get_runtime(uuid.UUID(row["workspace_id"]))
                proven_stopped = await self._instance_proven_stopped(
                    uuid.UUID(row["workspace_id"]), row["instance_id"]
                )
                if (
                    not proven_stopped
                    and await runtime.close_managed_process(
                        row["instance_id"], row["control_path"]
                    )
                    is not True
                ):
                    closed = False
                    continue
                cached = self._recording_handles.get(row["recording_id"])
                if cached and not proven_stopped:
                    # The durable guest close above is authoritative. Also release
                    # local pipes; transport failure cannot erase the guest fence.
                    try:
                        await cached[0].process_close(cached[1])
                    except Exception:
                        logger.warning(
                            "recording_transport_cleanup_failed",
                            recording_id=row["recording_id"],
                            exc_info=True,
                        )
                    self._recording_handles.pop(row["recording_id"], None)
                self._recording_handles.pop(row["recording_id"], None)
                waiter = self._recording_waiters.pop(row["recording_id"], None)
                if waiter:
                    if not waiter.done():
                        waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)
                await self.lease_store.recording_state(row["recording_id"], "closed")
            except Exception:
                closed = False
                logger.exception(
                    "recording_group_cleanup_unverified",
                    recording_id=row["recording_id"],
                )
        return closed

    async def _managed_record_stop(
        self, workspace_id: uuid.UUID, payload: JsonObject
    ) -> JsonObject:
        lock = await self._desktop_lock(workspace_id)
        async with lock:
            owner = await self._recording_owner(workspace_id, payload)
            rows = await self.lease_store.recordings(owner["lease_id"])
            if not rows:
                # stop-before-start is also an intent fence, not merely a read.
                # A later delayed start for this attempt must not launch ffmpeg.
                recording_id = str(uuid.uuid4())
                row: LeaseRow = {
                    "recording_id": recording_id,
                    "lease_id": owner["lease_id"],
                    "workspace_id": str(workspace_id),
                    "instance_id": owner["instance_id"],
                    "owner_id": owner["owner_id"],
                    "epoch": owner["epoch"],
                    "control_path": _control_path(recording_id),
                    "path": f"{COMPUTER_USE_RECORD_DIR}/{owner['owner_id']}/session.mp4",
                    "state": "closing",
                }
                await self.lease_store.reserve_recording(row)
                rows = [row]
            for row in rows:
                await self.lease_store.recording_state(row["recording_id"], "closing")
        if not await self._cleanup_lease_recordings(owner["lease_id"]):
            raise RuntimeError("Recording termination unverified")
        return {"ok": True, "path": rows[0]["path"]}
