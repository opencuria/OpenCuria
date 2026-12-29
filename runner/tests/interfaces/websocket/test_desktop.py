"""Runner desktop handlers: viewer leases, lifecycle announcements, tunnels."""

import asyncio
import contextlib
import sqlite3
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.websocket.updates import CAPABILITIES
from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import GuestCommand, RuntimeStatus, RuntimeWorkspaceInfo
from src.service import WorkspaceService
from src.services.sessions.desktop.lease_store import LeaseIntent
from src.services.sessions.desktop.process import DESKTOP_STOP_COMMAND
from src.versions import runner_version
from tests.support.interface import FakeWorkspaceService, make_interface
from tests.support.runtime import FakeRuntime


class _MaintenanceRuntime(FakeRuntime):
    """One running workspace whose desktop stop exec marks maintenance."""

    def __init__(self, workspace_id: uuid.UUID, stopping: asyncio.Event) -> None:
        self._workspace_id = workspace_id
        self._stopping = stopping

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        return RuntimeStatus(instance_id, "running")

    async def workspace_incarnation(self, _workspace_id):
        return ({"runtime": "qemu", "resource_id": "instance-1"}, "running")

    @override
    async def list_workspaces(self) -> list[RuntimeWorkspaceInfo]:
        return [RuntimeWorkspaceInfo(str(self._workspace_id), "instance-1", "running")]

    def get_guest_ip(self, instance_id, workspace_id):
        return "127.0.0.1"

    def get_workspace_network_name(self, workspace_id):
        return "workspace-net"

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        if command.argv == ["bash", "-lc", DESKTOP_STOP_COMMAND]:
            self._stopping.set()
            return 0, ""
        if command.argv[0:2] == ["sh", "-lc"]:
            return 0, "stopped"
        return 0, ""


class WebSocketDesktopTests(unittest.IsolatedAsyncioTestCase):
    async def test_observation_announces_desktop_ended_by_maintenance(self) -> None:
        """Observe maintenance stop using the canonical registry cache."""
        with tempfile.TemporaryDirectory() as state_dir:
            workspace_id = uuid.uuid4()
            maintenance_started = asyncio.Event()

            service = WorkspaceService(
                _MaintenanceRuntime(workspace_id, maintenance_started),
                RunnerSettings(state_dir=state_dir),
            )
            service.registry._cache[workspace_id] = WorkspaceInfo(
                workspace_id, "instance-1", "running"
            )
            assert not hasattr(service, "_cache")
            interface = make_interface(
                service,
                RunnerSettings(state_dir=state_dir, inventory_interval=10**12),
            )
            interface._sio.connected = True
            interface._operations.replay = AsyncMock()
            emitted = asyncio.Event()

            async def emit(event, payload):
                if event == "desktop:stopped":
                    assert payload["workspace_id"] == str(workspace_id)
                    emitted.set()

            interface._sio.emit = AsyncMock(side_effect=emit)
            session = DesktopSession(workspace_id, "instance-1", generation=4)
            service.desktop._desktop_sessions[workspace_id] = session
            service.desktop._desktop_generations[workspace_id] = 4
            await service.desktop.lease_store.reserve(
                LeaseIntent(
                    str(workspace_id),
                    "instance-1",
                    "expired-viewer-lease",
                    "viewer",
                    "viewer-owner",
                    service.desktop.epoch,
                    1,
                ),
                180,
            )
            await service.desktop.lease_store.activate(
                "expired-viewer-lease", service.desktop.epoch, 1
            )
            # Persist an already-expired owner so real maintenance selects
            # the workspace immediately, without waiting on lease wall-clock TTL.
            lease_path = service.desktop.lease_store.path

            def expire_lease() -> None:
                with sqlite3.connect(lease_path) as db:
                    db.execute(
                        "UPDATE desktop_leases SET expires_at=expires_at-3600 "
                        "WHERE lease_id='expired-viewer-lease'"
                    )

            await asyncio.to_thread(expire_lease)
            # The real manager maintenance cleans the expired owner and stops
            # the desktop; this event marks its stop exec before the event is
            # announced by the observation loop.
            observation = asyncio.create_task(interface._observation_loop())
            try:
                await asyncio.wait_for(maintenance_started.wait(), timeout=2)
                await asyncio.wait_for(emitted.wait(), timeout=2)
            finally:
                observation.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await observation
                interface._operations.journal.close()

            interface._sio.emit.assert_any_await(
                "desktop:stopped",
                {
                    "workspace_id": str(workspace_id),
                    "stopped": True,
                    "generation": 4,
                    "epoch": interface._desktop_epoch,
                },
            )
            assert workspace_id not in service.desktop._desktop_sessions
            lease = await service.desktop.lease_store.get("expired-viewer-lease")
            assert lease is not None
            assert lease["state"] == "expired"

    async def test_connect_snapshot_is_reused_for_first_heartbeat(self) -> None:
        """Connect snapshot is not immediately re-probed for the first heartbeat."""
        service = FakeWorkspaceService()
        workspaces = [{"workspace_id": str(uuid.uuid4()), "status": "running"}]
        service.registry.get_workspace_heartbeat_statuses.return_value = workspaces
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.connected = True
        emitted = asyncio.Event()

        async def _emit(event, payload):
            if event == "runner:heartbeat":
                emitted.set()

        interface._sio.emit = AsyncMock(side_effect=_emit)
        heartbeat = asyncio.create_task(
            interface._heartbeat_loop(initial_workspaces=workspaces)
        )
        await asyncio.wait_for(emitted.wait(), timeout=1)
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat

        service.registry.sync_from_runtime.assert_not_awaited()
        service.registry.get_workspace_heartbeat_statuses.assert_not_awaited()

    async def test_connect_recovers_desktop_sessions_before_reannounce(self) -> None:
        service = FakeWorkspaceService()
        service.registry.get_workspace_heartbeat_statuses = AsyncMock(
            return_value=[
                {
                    "workspace_id": str(uuid.uuid4()),
                    "status": "running",
                    "desktop": {
                        "port": 6901,
                        "guest_ip": "127.0.0.1",
                    },
                }
            ]
        )

        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()

        await interface._sio.handlers["/"]["connect"]()

        # Registration must finish before slow observation starts.
        service.registry.sync_from_runtime.assert_not_awaited()
        interface._sio.emit.assert_any_await(
            "runner:register",
            {
                "status": "ready",
                "inventory_epoch": interface._inventory_epoch,
                "desktop_leases": {"epoch": interface._desktop_epoch},
                "version": str(runner_version()),
                "capabilities": list(CAPABILITIES),
                "update": None,
            },
        )
        await interface.stop()

    async def test_blocked_inventory_does_not_block_health_or_operation_lease(self):
        import asyncio
        from unittest.mock import patch

        # Replace only this module's clock reference, not asyncio's clock.
        fresh_host_clock = patch(
            "src.interfaces.websocket.interface.time",
            SimpleNamespace(monotonic=lambda: 1.0),
        )
        fresh_host_clock.start()
        self.addCleanup(fresh_host_clock.stop)
        service = FakeWorkspaceService()
        blocked = asyncio.Event()
        entered = asyncio.Event()

        async def scan():
            entered.set()
            await blocked.wait()

        service.inventory_for_runner = AsyncMock(side_effect=scan)
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp(), inventory_interval=0)
        )
        interface._sio.connected = True
        emitted = asyncio.Event()

        async def emit(event, data):
            if (
                event == "runner:heartbeat"
                and data.get("workspace_states_observed") is False
            ):
                assert data["snapshot_complete"] is False
                emitted.set()

        interface._sio.emit = AsyncMock(side_effect=emit)
        interface._operations.replay = AsyncMock()
        interface._operations.heartbeat = AsyncMock()
        observation = asyncio.create_task(interface._observation_loop())
        heartbeat = None
        try:
            # Explicit inventory_interval=0 forces the scan on the first tick,
            # even on a freshly booted CI host whose monotonic uptime is <120s.
            # Keep initialization bounded without assuming host performance.
            await asyncio.wait_for(entered.wait(), 10)
            heartbeat = asyncio.create_task(interface._heartbeat_loop())
            await asyncio.wait_for(emitted.wait(), 10)
            interface._operations.heartbeat.assert_awaited()
            assert not blocked.is_set()
            assert not observation.done()
        finally:
            tasks = [task for task in (heartbeat, observation) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @staticmethod
    def _viewer_lease(
        workspace_id: uuid.UUID, *, revision: int = 1
    ) -> dict[str, object]:
        return {
            "lease_id": f"viewer-{workspace_id}",
            "kind": "viewer",
            "owner_id": "viewer-owner",
            "revision": revision,
            "epoch": "runner-desktop-epoch",
        }

    async def test_start_desktop_emits_qemu_proxy_metadata(self) -> None:
        service = FakeWorkspaceService()
        service.desktop.get_desktop_guest_ip = lambda workspace_id: "10.100.0.2"
        service.desktop.get_desktop_network_name = lambda workspace_id: ""
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()

        task_id = "desktop-task-1"
        workspace_id = uuid.uuid4()
        lease = self._viewer_lease(workspace_id)
        handler = interface._sio.handlers["/"]["task:start_desktop"]
        await handler(
            {
                "task_id": task_id,
                "workspace_id": str(workspace_id),
                **lease,
                "desktop_width": 1280,
                "desktop_height": 720,
            }
        )

        service.desktop.desktop_action.assert_awaited_once_with(
            workspace_id,
            "hold",
            {**lease, "desktop_width": 1280, "desktop_height": 720},
        )
        events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert events == ["desktop:process", "desktop:started"]
        started = interface._sio.emit.await_args_list[-1].args[1]
        assert started == {
            "workspace_id": str(workspace_id),
            "port": 6901,
            "guest_ip": "10.100.0.2",
            "viewer": True,
            "computer_use": False,
            "mcp": False,
            "holder_count": 1,
            "generation": 1,
            "epoch": interface._desktop_epoch,
            "ok": True,
            "task_id": task_id,
        }

    async def test_start_uses_current_ownership_after_concurrent_viewer_release(self):
        service = FakeWorkspaceService()
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        workspace_id = uuid.uuid4()
        lease = self._viewer_lease(workspace_id)

        async def release_during_announcement(event, payload):
            if event == "desktop:process":
                session = service.desktop.get_desktop_session(workspace_id)
                assert session is not None
                session.viewer_held = False
                session.computeruse_run_ids = {"active-run"}

        interface._sio.emit = AsyncMock(side_effect=release_during_announcement)
        await interface._sio.handlers["/"]["task:start_desktop"](
            {"task_id": "hold", "workspace_id": str(workspace_id), **lease}
        )
        started = interface._sio.emit.await_args_list[-1].args[1]
        assert not started["viewer"]
        assert started["computer_use"]

    async def test_stop_desktop_emits_stopped_when_process_ends(self) -> None:
        service = FakeWorkspaceService()
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()
        task_id = "desktop-stop-1"
        workspace_id = uuid.uuid4()
        lease = self._viewer_lease(workspace_id)

        handler = interface._sio.handlers["/"]["task:stop_desktop"]
        await handler({"task_id": task_id, "workspace_id": str(workspace_id), **lease})

        service.desktop.desktop_action.assert_awaited_once_with(
            workspace_id, "release", lease
        )
        events = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "desktop:stopped" in events
        assert "desktop:viewer_released" in events
        stopped = next(
            call.args[1]
            for call in interface._sio.emit.await_args_list
            if call.args[0] == "desktop:stopped"
        )
        assert stopped["workspace_id"] == str(workspace_id)
        assert stopped["generation"] == 0
        assert stopped["epoch"] == "runner-desktop-epoch"

    async def test_stop_during_replacement_close_announces_current_generation(
        self,
    ) -> None:
        """A stop awaited during tunnel close must not publish stale generation."""
        import asyncio

        service = FakeWorkspaceService()
        workspace_id = uuid.uuid4()
        old = DesktopSession(workspace_id, "instance", viewer_held=True, generation=4)
        new = DesktopSession(workspace_id, "instance", viewer_held=True, generation=5)
        current: dict[str, DesktopSession | None] = {"session": None}
        service.desktop.get_desktop_session = lambda workspace_id: current["session"]
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        service.desktop.get_desktop_state_payload = lambda workspace_id: {
            "workspace_id": str(workspace_id),
            "port": 6901,
            "guest_ip": "10.0.0.5",
            "generation": 5,
            "epoch": interface._desktop_epoch,
            "viewer": True,
            "computer_use": False,
            "mcp": False,
            "holder_count": 1,
        }
        interface._sio.emit = AsyncMock()
        close_entered = asyncio.Event()
        release_close = asyncio.Event()

        close_calls = 0

        async def blocked_close(
            workspace_id: uuid.UUID,
            *,
            generation: int | None = None,
            keep_generation: int | None = None,
            include_generation: bool = False,
        ) -> None:
            nonlocal close_calls
            close_calls += 1
            if close_calls == 1:
                close_entered.set()
                await release_close.wait()

        interface._desktop_proxy.close_workspace = blocked_close
        stale_stop = asyncio.create_task(
            interface._announce_desktop_change(
                workspace_id,
                old,
                {"stopped": True, "generation": 4, "epoch": interface._desktop_epoch},
            )
        )
        await asyncio.wait_for(close_entered.wait(), 1)
        current["session"] = new
        release_close.set()
        await stale_stop
        await interface._announce_desktop_change(
            workspace_id,
            new,
            {"stopped": False, "generation": 5, "epoch": interface._desktop_epoch},
        )
        emitted = [call.args for call in interface._sio.emit.await_args_list]
        assert [event for event, _ in emitted] == ["desktop:process"]
        assert [payload["generation"] for _, payload in emitted] == [5]
        assert emitted[0][1]["epoch"] == interface._desktop_epoch

    async def test_concurrent_release_prevents_started_event_after_tunnel_close(
        self,
    ) -> None:
        """A viewer released during tunnel invalidation cannot emit stale start."""
        workspace_id = uuid.uuid4()
        lease = self._viewer_lease(workspace_id)
        old = DesktopSession(workspace_id, "instance", generation=4)
        started = DesktopSession(
            workspace_id, "instance", viewer_held=True, generation=5
        )
        current: dict[str, DesktopSession | None] = {"session": old}
        service = FakeWorkspaceService()
        service.desktop.get_desktop_session = lambda workspace_id: current["session"]
        service.desktop.get_desktop_generation = lambda workspace_id: 5

        async def desktop_action(_workspace_id, action, _args=None):
            if action == "hold":
                current["session"] = started
                return {
                    "ok": True,
                    "port": 6901,
                    "generation": 5,
                    "epoch": "runner-desktop-epoch",
                }
            current["session"] = None
            return {
                "ok": True,
                "stopped": True,
                "process_alive": False,
                "generation": 5,
                "epoch": "runner-desktop-epoch",
            }

        service.desktop.desktop_action = AsyncMock(side_effect=desktop_action)
        service.desktop.get_desktop_state_payload = lambda workspace_id: (
            {
                "workspace_id": str(workspace_id),
                "port": 6901,
                "guest_ip": "10.0.0.5",
                "viewer": True,
                "generation": 5,
                "epoch": "runner-desktop-epoch",
            }
            if current["session"] is not None
            else None
        )
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()
        close_entered = asyncio.Event()
        release_start_close = asyncio.Event()
        close_calls = 0

        async def blocked_close(
            workspace_id: uuid.UUID,
            *,
            generation: int | None = None,
            keep_generation: int | None = None,
            include_generation: bool = False,
        ) -> None:
            nonlocal close_calls
            close_calls += 1
            if close_calls == 1:
                close_entered.set()
                await release_start_close.wait()

        interface._desktop_proxy.close_workspace = blocked_close
        start = asyncio.create_task(
            interface._sio.handlers["/"]["task:start_desktop"](
                {"task_id": "start-race", "workspace_id": str(workspace_id), **lease}
            )
        )
        await asyncio.wait_for(close_entered.wait(), 1)
        await interface._sio.handlers["/"]["task:stop_desktop"](
            {"task_id": "stop-race", "workspace_id": str(workspace_id), **lease}
        )
        release_start_close.set()
        await start

        emitted = [call.args[0] for call in interface._sio.emit.await_args_list]
        assert "desktop:stopped" in emitted
        assert "desktop:started" not in emitted
        assert [
            call.args[0:2] for call in service.desktop.desktop_action.await_args_list
        ] == [(workspace_id, "hold"), (workspace_id, "release")]

    async def test_stop_desktop_emits_viewer_released_when_computer_use_holds(
        self,
    ) -> None:
        service = FakeWorkspaceService()
        workspace_id = uuid.uuid4()
        from unittest.mock import MagicMock

        session = MagicMock()
        session.generation = 2
        session.viewer_held = True
        session.computeruse_run_ids = {"run-1"}
        service.desktop.sessions[workspace_id] = session
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()
        task_id = "desktop-stop-2"
        lease = self._viewer_lease(workspace_id)

        handler = interface._sio.handlers["/"]["task:stop_desktop"]
        await handler({"task_id": task_id, "workspace_id": str(workspace_id), **lease})

        service.desktop.desktop_action.assert_awaited_once_with(
            workspace_id, "release", lease
        )
        interface._sio.emit.assert_awaited_with(
            "desktop:viewer_released",
            {
                "ok": True,
                "stopped": False,
                "process_alive": True,
                "viewer": False,
                "viewer_held": False,
                "computer_use": True,
                "computer_use_active": True,
                "mcp": False,
                "holder_count": 1,
                "generation": 2,
                "epoch": "runner-desktop-epoch",
                "task_id": task_id,
                "workspace_id": str(workspace_id),
            },
        )

    async def test_desktop_proxy_http_request_never_forwards_query_string(
        self,
    ) -> None:
        """Viewer URLs may carry backend credentials; the guest never sees them."""
        service = FakeWorkspaceService()
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._desktop_proxy.fetch_http = AsyncMock(
            return_value={
                "status": 200,
                "headers": [["Content-Type", "text/plain"]],
                "body": "ZGVza3RvcA==",
                "body_encoding": "base64",
            }
        )

        workspace_id = uuid.uuid4()
        handler = interface._sio.handlers["/"]["desktop:proxy_http_request"]
        result = await handler(
            {
                "workspace_id": str(workspace_id),
                "path": "/vnc.html",
                "query_string": "token=secret",
            }
        )

        interface._desktop_proxy.fetch_http.assert_awaited_once_with(
            workspace_id, "/vnc.html"
        )
        assert result["status"] == 200

    async def test_desktop_proxy_ws_open_failure_returns_sanitized_ack(self) -> None:
        service = FakeWorkspaceService()
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._desktop_proxy.open_tunnel = AsyncMock(
            side_effect=OSError("private upstream details")
        )
        handler = interface._sio.handlers["/"]["desktop:proxy_ws_open"]
        result = await handler(
            {"workspace_id": str(uuid.uuid4()), "tunnel_id": "failed-open"}
        )
        assert result == {"ok": False, "error": "Desktop connection unavailable"}

    async def test_disconnect_closes_proxy_and_drops_partial_uploads(self) -> None:
        interface = make_interface(
            FakeWorkspaceService(), RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._desktop_proxy.close_all = AsyncMock()
        interface._uploads.clear = Mock()
        await interface._sio.handlers["/"]["disconnect"]()
        interface._desktop_proxy.close_all.assert_awaited_once_with()
        interface._uploads.clear.assert_called_once_with()


async def test_off_contract_desktop_requests_get_their_answers() -> None:
    """Nothing off the contract reaches the desktop service or the proxy."""
    service = FakeWorkspaceService()
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    interface._sio.emit = emit = AsyncMock()
    interface._desktop_proxy = proxy = Mock()
    handlers = interface._sio.handlers["/"]
    ws = str(uuid.uuid4())

    await handlers["task:start_desktop"]({"task_id": "t1", "workspace_id": ws})
    await handlers["harness:desktop_action"](
        {"workspace_id": ws, "request_id": "r1", "action": "hold", "args": []}
    )
    written = await handlers["desktop:clipboard_write"]({"workspace_id": ws})
    response = await handlers["desktop:proxy_http_request"]({"workspace_id": ws})
    opened = await handlers["desktop:proxy_ws_open"](
        {"workspace_id": ws, "tunnel_id": "t", "subprotocols": "chat"}
    )
    await handlers["desktop:proxy_ws_send"]({"tunnel_id": "t", "encoding": "hex"})

    events = [c.args[0] for c in emit.await_args_list]
    assert events == ["workspace:error", "harness:desktop_action_result"]
    task_error, action_result = (c.args[1] for c in emit.await_args_list)
    assert task_error["task_id"] == "t1"
    assert "lease_id" in task_error["error"]
    assert (action_result["request_id"], "args" in action_result["error"]) == (
        "r1",
        True,
    )
    assert written["ok"] is False
    assert "text" in written["error"]
    assert response["status"] == 400
    assert opened["ok"] is False
    assert "subprotocols" in opened["error"]
    assert proxy.method_calls == []


async def test_a_clipboard_write_answers_its_outcome() -> None:
    service = FakeWorkspaceService()
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    write = interface._sio.handlers["/"]["desktop:clipboard_write"]
    ws = str(uuid.uuid4())
    clipboard = AsyncMock(side_effect=[None, RuntimeError("no display")])

    with patch.object(
        service.desktop, "write_desktop_clipboard", clipboard, create=True
    ):
        assert await write({"workspace_id": ws, "text": "hi"}) == {"ok": True}
        assert await write({"workspace_id": ws, "text": "hi"}) == {
            "ok": False,
            "error": "no display",
        }
    clipboard.assert_awaited_with(uuid.UUID(ws), "hi")
