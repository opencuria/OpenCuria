"""Runner-local capture admission using the registry's lifecycle boundary."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .workspace_registry import LifecycleMark, WorkspaceRegistry


class CaptureFence:
    """Reject new work during capture and drain only active runtime calls.

    The registry supplies the sole lifecycle lock. Backend persisted ownership
    still fences the wider stop/scrub/capture operation and reconnect gaps.
    """

    def __init__(self, registry: WorkspaceRegistry | None = None) -> None:
        self._registry = registry
        self._capturing: set[uuid.UUID] = set()
        self._users: dict[tuple[uuid.UUID, asyncio.Task[object] | None], int] = {}
        self._changed = asyncio.Condition()
        self._marks: dict[
            tuple[uuid.UUID, asyncio.Task[object] | None], LifecycleMark
        ] = {}
        self._coordinated: set[tuple[uuid.UUID, asyncio.Task[object] | None]] = set()

    def check_available(self, workspace_id: uuid.UUID) -> None:
        """Reject unadmitted work while this workspace is being captured."""
        key = (workspace_id, asyncio.current_task())
        if key not in self._users and workspace_id in self._capturing:
            raise RuntimeError("Workspace is capturing image")

    @asynccontextmanager
    async def interaction(
        self, workspace_id: uuid.UUID, *, coordinated: bool = False
    ) -> AsyncGenerator[None, None]:
        """Admit after the lifecycle boundary, rejecting stale queued work.

        Coordinated callers already own the registry lock. Nested calls reuse
        admission, so lifecycle cleanup can close streams without reacquiring it.
        """
        key = (workspace_id, asyncio.current_task())
        self.check_available(workspace_id)
        if key not in self._users and not coordinated and self._registry is not None:
            async with self._registry.live_boundary(workspace_id):
                self.check_available(workspace_id)
                self._users[key] = 1
        else:
            self._users[key] = self._users.get(key, 0) + 1
        if self._registry is not None and key not in self._marks:
            self._marks[key] = self._registry.lifecycle_mark(workspace_id)
        if coordinated:
            self._coordinated.add(key)
        try:
            yield
        finally:
            self._users[key] -= 1
            if not self._users[key]:
                del self._users[key]
                self._marks.pop(key, None)
                self._coordinated.discard(key)
            async with self._changed:
                self._changed.notify_all()

    def check_current(self, workspace_id: uuid.UUID) -> None:
        """Reject admitted work made stale while waiting for a manager lock."""
        key = (workspace_id, asyncio.current_task())
        if self._registry is not None and key not in self._coordinated:
            mark = self._marks.get(key)
            if mark is not None and self._registry.lifecycle_changed(
                workspace_id, mark
            ):
                self._registry.get_cached(workspace_id)
                raise RuntimeError("Workspace lifecycle changed while waiting")

    @asynccontextmanager
    async def capture(self, workspace_id: uuid.UUID) -> AsyncGenerator[None, None]:
        """Hold capture admission until exit, releasing on errors/cancellation.

        The caller must acquire the existing lifecycle context before draining,
        allowing an already-running stop to finish its stream cleanup first.
        """
        if workspace_id in self._capturing:
            raise RuntimeError("Workspace is capturing image")
        self._capturing.add(workspace_id)
        try:
            yield
        finally:
            self._capturing.remove(workspace_id)

    async def drain(self, workspace_id: uuid.UUID) -> None:
        """Wait for active calls, not idle stream sessions."""
        async with self._changed:
            await self._changed.wait_for(
                lambda: not any(ws == workspace_id for ws, _ in self._users)
            )
