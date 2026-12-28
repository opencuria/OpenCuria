"""Workspace cache ownership, runtime resolution, and status reporting.

The registry merges runtime inventory while fencing lifecycle-owned cache
entries. Optional hooks provide desktop and background-process heartbeat data.
Other modules read the cache and lifecycle fence only through its public API.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import structlog

from src.config import RunnerSettings
from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import (
    OBSERVATION_TIMEOUT,
    TEMPORARY_GUEST_PREFIXES,
    RuntimeBackend,
)
from src.runtime.diagnostics import WORKSPACE_EXISTS, OperationRejectedError
from src.runtime.json_values import JsonObject

logger = structlog.get_logger(__name__)

#: Probe whether a workspace's desktop process is alive.
DesktopLivenessProbe = Callable[[uuid.UUID], Awaitable[bool]]
#: Report the tracked background processes of a running workspace.
ProcessHeartbeat = Callable[[WorkspaceInfo], Awaitable[list[JsonObject]]]


class DesktopHeartbeatSource(Protocol):
    """What workspace heartbeats read from the desktop manager."""

    epoch: str

    def get_desktop_session(self, workspace_id: uuid.UUID) -> DesktopSession | None:
        """Return the tracked desktop session of a workspace."""
        ...

    def get_desktop_generation(self, workspace_id: uuid.UUID) -> int:
        """Return the generation of a workspace's desktop."""
        ...

    async def reconcile_heartbeat_session(
        self,
        workspace_id: uuid.UUID,
        expected_session: DesktopSession | None,
        *,
        workspace_running: bool,
        liveness_probe: DesktopLivenessProbe | None = None,
    ) -> tuple[JsonObject | None, bool, int]:
        """Return the desktop payload, whether it is tracked, and its generation."""
        ...


@runtime_checkable
class UsageReporter(Protocol):
    """A runtime that measures the resources its workspaces use."""

    async def get_workspace_usage(self, instance_id: str) -> dict[str, int] | None:
        """Return host-observed counters of one workspace, if known."""
        ...


@dataclass(frozen=True)
class LifecycleMark:
    """Lifecycle fence position of one workspace when an observation began.

    The default is a workspace that has never run a lifecycle operation.
    """

    epoch: int = 0
    active: bool = False
    #: Counts only operations after which the guest may have ended or changed.
    guest_epoch: int = 0


class WorkspaceRegistry:
    """Owns the in-memory workspace cache and runtime resolution.

    The runner composition root injects the shared runtime. Optional
    hooks provide desktop and background-process heartbeat data.
    """

    def __init__(
        self,
        runtime: RuntimeBackend | None = None,
        settings: RunnerSettings | None = None,
    ) -> None:
        self._runtime = runtime
        self._settings = settings
        self._cache: dict[uuid.UUID, WorkspaceInfo] = {}
        self._epochs: dict[uuid.UUID, int] = {}
        self._guest_epochs: dict[uuid.UUID, int] = {}
        self._active: set[uuid.UUID] = set()
        self._lifecycle_locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._refresh_lock = asyncio.Lock()
        # Optional cross-cluster hooks, set by the runner composition root.
        # All default to ``None`` so
        # the registry stays unit-testable in isolation.
        self.desktop_manager: DesktopHeartbeatSource | None = None
        self.process_heartbeat: ProcessHeartbeat | None = None
        self.desktop_live: DesktopLivenessProbe | None = None

    # -- cache ownership -------------------------------------------------

    def register_new_workspace(self, info: WorkspaceInfo) -> None:
        """Reserve a new workspace without erasing an existing incarnation."""
        if info.workspace_id in self._cache:
            raise OperationRejectedError(
                WORKSPACE_EXISTS, f"Workspace {info.workspace_id} already exists"
            )
        self._cache[info.workspace_id] = info

    def discard_reservation(self, info: WorkspaceInfo) -> None:
        """Drop a reservation whose creation was refused before any allocation."""
        if self._cache.get(info.workspace_id) is info:
            del self._cache[info.workspace_id]

    def evict(self, workspace_id: uuid.UUID) -> None:
        """Forget a workspace whose resource ended or vanished from the runtime."""
        self._cache.pop(workspace_id, None)

    def find_cached(self, workspace_id: uuid.UUID) -> WorkspaceInfo | None:
        """Return the cached workspace, or None when it is unknown."""
        return self._cache.get(workspace_id)

    def cached_workspaces(self) -> dict[uuid.UUID, WorkspaceInfo]:
        """Return a point-in-time copy of the cache, safe to iterate across awaits."""
        return dict(self._cache)

    # -- lifecycle fence -------------------------------------------------

    def lifecycle_mark(self, workspace_id: uuid.UUID) -> LifecycleMark:
        """Record the lifecycle fence of one workspace before observing it."""
        return LifecycleMark(
            self._epochs.get(workspace_id, 0),
            workspace_id in self._active,
            self._guest_epochs.get(workspace_id, 0),
        )

    def lifecycle_marks(self) -> dict[uuid.UUID, LifecycleMark]:
        """Record every workspace's fence before a scan; absent ids are unmarked."""
        return {
            workspace_id: self.lifecycle_mark(workspace_id)
            for workspace_id in self._epochs
        }

    def guest_changed(self, workspace_id: uuid.UUID, mark: LifecycleMark) -> bool:
        """Return True when the guest may have ended or changed since *mark*.

        That is after every lifecycle operation that does not keep the guest.
        """
        return mark.guest_epoch != self._guest_epochs.get(workspace_id, 0)

    def observation_current(self, workspace_id: uuid.UUID, mark: LifecycleMark) -> bool:
        """Return True when an observation begun at *mark* may still be applied.

        Lifecycle operations own the cache entry and its evidence while they
        run, so observations made during or across one are stale.
        """
        return (
            not mark.active
            and workspace_id not in self._active
            and mark.epoch == self._epochs.get(workspace_id, 0)
        )

    def _advance_fence(self, workspace_id: uuid.UUID, *, keeps_guest: bool) -> None:
        """Make what was observed or admitted until now stale."""
        epochs = [self._epochs] if keeps_guest else [self._epochs, self._guest_epochs]
        for each in epochs:
            each[workspace_id] = each.get(workspace_id, 0) + 1

    @asynccontextmanager
    async def lifecycle(
        self, workspace_id: uuid.UUID, *, keeps_guest: bool = False
    ) -> AsyncGenerator[None, None]:
        """Serialize one resource, not heartbeats or unrelated workspaces.

        Epochs fence inventory which started before/during an awaited operation.
        Even failures advance the fence: their pre-operation snapshot is unsafe.
        An operation that keeps the guest makes no live work stale: what waited
        for its end goes on.
        """
        lock = self._lifecycle_locks.setdefault(workspace_id, asyncio.Lock())
        async with lock:
            self._advance_fence(workspace_id, keeps_guest=keeps_guest)
            self._active.add(workspace_id)
            try:
                yield
            finally:
                self._active.remove(workspace_id)
                self._advance_fence(workspace_id, keeps_guest=keeps_guest)

    @asynccontextmanager
    async def live_boundary(
        self, workspace_id: uuid.UUID
    ) -> AsyncGenerator[None, None]:
        """Admit live work after pending lifecycle effects, rejecting stale waits.

        Share the lifecycle mutex only for admission, not the runtime operation:
        stop must remain able to close processes whose reads are in flight.
        """
        mark = self.lifecycle_mark(workspace_id)
        lock = self._lifecycle_locks.setdefault(workspace_id, asyncio.Lock())
        async with lock:
            if self.guest_changed(workspace_id, mark):
                # Preserve the established missing-workspace error after remove.
                self.get_cached(workspace_id)
                raise RuntimeError("Workspace lifecycle changed while waiting")
            yield

    async def _observe_runtime(self) -> dict[uuid.UUID, WorkspaceInfo]:
        """Enumerate the runtime's workspaces (build/capture guests excluded)."""
        if self._runtime is None:
            raise RuntimeError("Workspace runtime is unavailable")
        observed: dict[uuid.UUID, WorkspaceInfo] = {}
        for info in await self._runtime.list_workspaces():
            if info.workspace_id.startswith(TEMPORARY_GUEST_PREFIXES):
                continue  # Image build and capture guests are no workspaces.
            try:
                ws_id = uuid.UUID(info.workspace_id)
            except ValueError:
                logger.warning(
                    "skipping_invalid_workspace_id", raw_id=info.workspace_id
                )
                continue
            observed[ws_id] = WorkspaceInfo(
                workspace_id=ws_id,
                instance_id=info.instance_id,
                status=info.status,
            )
        return observed

    async def sync_from_runtime(self) -> None:
        """Merge observations without detaching lifecycle-owned cache objects."""
        async with self._refresh_lock:
            marks = self.lifecycle_marks()
            # Collect first: a failed/incomplete enumeration must not delete cache.
            observed = await self._observe_runtime()
            known = len(self._cache)

            for ws_id in self._cache.keys() | observed.keys():
                if not self.observation_current(
                    ws_id, marks.get(ws_id, LifecycleMark())
                ):
                    continue
                existing = self._cache.get(ws_id)
                incoming = observed.get(ws_id)
                if incoming is None:
                    if existing is not None and existing.status != "creating":
                        self._cache.pop(ws_id, None)
                elif (
                    existing is not None
                    and existing.instance_id == incoming.instance_id
                ):
                    # Credentials/progress are lifecycle-owned, never inventory-derived.
                    existing.status = incoming.status
                else:
                    # Different incarnation: no old credentials/proof can be inherited.
                    self._cache[ws_id] = incoming
            # This runs with every heartbeat: only a change is worth a log line.
            level = logging.INFO if len(self._cache) != known else logging.DEBUG
            logger.log(
                level, "cache_synced_from_runtime", workspace_count=len(self._cache)
            )

    def get_cached(self, workspace_id: uuid.UUID) -> WorkspaceInfo:
        """Look up a workspace in the cache or raise."""
        info = self._cache.get(workspace_id)
        if info is None:
            raise ValueError(f"Workspace {workspace_id} not found")
        return info

    def get_runtime(self, workspace_id: uuid.UUID) -> RuntimeBackend:
        """Return the runtime backend for a workspace."""
        self.get_cached(workspace_id)
        if self._runtime is None:
            raise RuntimeError("Workspace runtime is unavailable")
        return self._runtime

    def workspace_exists(self, workspace_id: uuid.UUID) -> bool:
        """Return True when *workspace_id* is present in the cache."""
        return workspace_id in self._cache

    async def _desktop_heartbeat(self, info: WorkspaceInfo) -> JsonObject:
        """Return the desktop fields of one workspace's heartbeat entry."""
        if self.desktop_manager is None:
            return {"desktop_session_tracked": False, "desktop": None}
        # DesktopManager serializes lifecycle probes and owns pruning.
        manager = self.desktop_manager
        try:
            payload, tracked, generation = await asyncio.wait_for(
                manager.reconcile_heartbeat_session(
                    info.workspace_id,
                    manager.get_desktop_session(info.workspace_id),
                    workspace_running=info.status == "running",
                    liveness_probe=self.desktop_live,
                ),
                OBSERVATION_TIMEOUT,
            )
        except asyncio.TimeoutError:
            # Unknown, as after a failed probe: the backend keeps what it has.
            logger.warning(
                "desktop_heartbeat_unanswered", workspace_id=str(info.workspace_id)
            )
            payload, tracked = None, True
            generation = manager.get_desktop_generation(info.workspace_id)
        return {
            "desktop_epoch": manager.epoch,
            "desktop_generation": generation,
            "desktop_session_tracked": tracked,
            "desktop": payload,
        }

    async def get_workspace_heartbeat_statuses(self) -> list[JsonObject]:
        """Return workspace heartbeat payload including live desktop sessions.

        Workspaces are asked at once and each has a deadline, so a guest that
        never answers does not keep the states of all others from the backend.
        """

        async def observe(info: WorkspaceInfo) -> JsonObject:
            item: JsonObject = {
                "workspace_id": str(info.workspace_id),
                "status": info.status,
            }
            item.update(await self._desktop_heartbeat(info))
            processes: list[JsonObject] = []
            if info.status == "running" and self.process_heartbeat is not None:
                processes = await self.process_heartbeat(info)
            item["processes"] = processes
            return item

        return await asyncio.gather(*map(observe, list(self._cache.values())))

    async def get_vm_metrics(self) -> dict[str, dict[str, int]]:
        """Collect host-observed metrics for QEMU workspaces."""
        runtime = self._runtime
        if not isinstance(runtime, UsageReporter):
            return {}

        async def collect(
            workspace_id: uuid.UUID, info: WorkspaceInfo
        ) -> dict[str, int] | None:
            try:
                return await runtime.get_workspace_usage(info.instance_id)
            except Exception:
                logger.exception(
                    "vm_metrics_collect_failed",
                    workspace_id=str(workspace_id),
                )
                return None

        # Guest probes are bounded per VM; collect concurrently so one slow
        # guest does not delay the report of all others.
        entries = list(self._cache.items())
        results = await asyncio.gather(
            *(collect(workspace_id, info) for workspace_id, info in entries)
        )
        return {
            str(workspace_id): usage
            for (workspace_id, _), usage in zip(entries, results, strict=True)
            if usage is not None
        }
