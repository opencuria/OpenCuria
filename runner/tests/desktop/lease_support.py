"""A lease store per test and desktop managers wired to it."""

import asyncio
import tempfile
import unittest
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock

from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import RuntimeStatus
from src.services.credentials import CredentialManager
from src.services.sessions.desktop.lease_store import (
    DesktopLeaseStore,
    LeaseIntent,
    LeaseRow,
)
from src.services.sessions.desktop.manager import DesktopManager
from src.services.sessions.desktop.process import DESKTOP_STOP_COMMAND
from src.services.workspace_lifecycle import LifecycleServices, WorkspaceLifecycle
from src.services.workspace_registry import WorkspaceRegistry
from tests.support.runtime import FakeRuntime, runtime_with


class DesktopLeaseTestCase(unittest.IsolatedAsyncioTestCase):
    """Builds a lease store, intents and fake desktop managers around one workspace."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = DesktopLeaseStore(self.directory.name)
        self.ws = uuid.uuid4()

    async def reserve(self, *, ttl: float = 180, **fields: Any) -> LeaseRow:
        values: dict[str, Any] = {
            "workspace_id": str(self.ws),
            "instance_id": "guest",
            "lease_id": "one",
            "kind": "mcp",
            "owner_id": "owner",
            "epoch": "epoch",
            "revision": 1,
        }
        values.update(fields)
        return await self.store.reserve(LeaseIntent(**values), ttl)

    async def lease(
        self, lease_id: str = "one", store: DesktopLeaseStore | None = None
    ) -> LeaseRow:
        """Return a lease row of the (test's) store; it must exist."""
        row = await (store or self.store).get(lease_id)
        assert row is not None
        return row

    def manager(
        self, close: Callable[[str], Awaitable[bool]] | None = None
    ) -> DesktopManager:
        manager = DesktopManager(
            get_cached=lambda _: WorkspaceInfo(self.ws, "guest", "running"),
            lease_store=self.store,
            epoch="epoch",
            close_owner_streams=close or AsyncMock(return_value=True),
        )
        manager._ensure_desktop_process_locked = AsyncMock(
            side_effect=lambda *a, **kw: manager._desktop_sessions.setdefault(
                self.ws, DesktopSession(self.ws, "guest")
            )
        )
        manager._verify_binding = AsyncMock()
        manager._stop_desktop_process = AsyncMock(
            side_effect=lambda *a, **kw: manager._desktop_sessions.pop(self.ws, None)
        )
        return manager

    def intent(self) -> dict[str, object]:
        return {
            "lease_id": "one",
            "kind": "mcp",
            "owner_id": "owner",
            "epoch": "epoch",
            "revision": 1,
        }

    async def recording_manager(
        self,
    ) -> tuple[DesktopManager, FakeRuntime, dict[str, object]]:
        async def wait_forever(_: object) -> None:
            await asyncio.sleep(3600)

        runtime = runtime_with(
            probe_managed_token=AsyncMock(
                return_value={"boot_id": "boot-1", "init_starttime": "123"}
            ),
            spawn_process=AsyncMock(return_value=object()),
            close_managed_process=AsyncMock(return_value=True),
            process_close=AsyncMock(return_value=True),
            process_detach=AsyncMock(),
            process_wait=AsyncMock(side_effect=wait_forever),
        )
        manager = self.manager()
        manager._get_runtime = lambda _: runtime
        manager._is_desktop_session_live = AsyncMock(return_value=True)
        manager._get_desktop_geometry = AsyncMock(return_value=(1920, 1080))
        intent = {**self.intent(), "kind": "computeruse", "owner_id": "run-1"}
        await manager.desktop_action(self.ws, "hold", intent)
        return manager, runtime, intent

    async def lifecycle_manager(
        self,
    ) -> tuple[
        DesktopManager, FakeRuntime, WorkspaceLifecycle, WorkspaceRegistry, AsyncMock
    ]:

        manager, runtime, _intent = await self.recording_manager()
        info = WorkspaceInfo(
            self.ws,
            "guest",
            "running",
        )
        registry = WorkspaceRegistry(runtime=runtime)
        registry._cache[self.ws] = info
        manager._get_cached = registry.get_cached
        runtime.stop_workspace = AsyncMock()
        runtime.remove_workspace = AsyncMock()
        runtime.get_workspace_status = AsyncMock(
            return_value=RuntimeStatus(instance_id="guest", status="running")
        )
        streams = AsyncMock()
        streams.confirm_workspace_ended.return_value = True
        streams.close_workspace_streams.return_value = 0
        credentials = CredentialManager()
        credentials.remove_workspace_credentials = AsyncMock()
        background = AsyncMock()
        background.drop_background_tracking.return_value = 0
        manager.release_workspace = AsyncMock(return_value=False)
        lifecycle = WorkspaceLifecycle(
            registry,
            runtime,
            LifecycleServices(
                credentials=credentials,
                exec_harness_command=AsyncMock(),
                background=background,
                streams=streams,
                desktop=manager,
            ),
        )
        await manager.desktop_action(self.ws, "record_start", {"run_id": "run-1"})
        self.addAsyncCleanup(self.cancel_record_watchers, manager)
        viewer = {**self.intent(), "lease_id": "viewer", "kind": "viewer"}
        await manager.desktop_action(self.ws, "hold", viewer)
        return manager, runtime, lifecycle, registry, streams

    async def cancel_record_watchers(self, manager: DesktopManager) -> None:
        for task in manager._recording_waiters.values():
            task.cancel()
        await asyncio.gather(
            *manager._recording_waiters.values(), return_exceptions=True
        )

    def guest_manager(
        self, *, stop_kills_xvnc: bool = True
    ) -> tuple[DesktopManager, dict[str, bool], list[list[str]]]:
        """Exercise the real stop path against a scripted guest."""
        guest = {"xvnc": True, "kills": stop_kills_xvnc}
        commands: list[list[str]] = []

        async def exec_command_wait(
            instance_id: str,
            command: list[str],
            workdir: str | None = None,
            env: dict[str, str] | None = None,
            *,
            max_output: int,
        ) -> tuple[int, str]:
            commands.append(list(command))
            argv = " ".join(command)
            if command == ["bash", "-lc", DESKTOP_STOP_COMMAND]:
                if guest["kills"]:
                    guest["xvnc"] = False
                return 0, ""
            if "pgrep" in argv:
                return (1, "") if guest["xvnc"] else (0, "")
            return 0, ""

        runtime = runtime_with(
            exec_command_wait=exec_command_wait,
            get_workspace_status=AsyncMock(
                return_value=RuntimeStatus(instance_id="guest", status="running")
            ),
        )
        manager = self.manager()
        del manager._stop_desktop_process
        manager._get_runtime = lambda _: runtime
        return manager, guest, commands

    def viewer(self, revision: int) -> dict[str, object]:
        return {
            "lease_id": "viewer-tab",
            "kind": "viewer",
            "owner_id": "user",
            "epoch": "epoch",
            "revision": revision,
        }
