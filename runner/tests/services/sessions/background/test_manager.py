"""Tests for background process management (service + websocket)."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
import unittest
import unittest.mock
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.models import WorkspaceInfo
from src.runtime.base import GuestCommand, RuntimeStatus
from src.service import WorkspaceService
from src.services.sessions.background.guest import (
    BACKGROUND_PROCESS_DIR,
    BackgroundLaunch,
)
from src.services.sessions.background.manager import BackgroundProcessManager
from src.services.workspace_targets import WorkspaceTargets
from tests.support.interface import make_interface
from tests.support.local_runtime import run_guest_command_sync
from tests.support.runtime import FakeRuntime


class BackgroundRuntime(FakeRuntime):
    """Fake runtime simulating detached processes without a VM."""

    def __init__(self) -> None:
        self.commands = AsyncMock(side_effect=self._dispatch)
        self.calls: list[GuestCommand] = []
        self.killed: list[str] = []
        self.alive: dict[int, bool] = {}
        self.exit_codes: dict[str, int | None] = {}
        self.next_pid = 100
        self.last_start_shell = ""
        self.ignore_term = False

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        return await self.commands(instance_id, command)

    async def _dispatch(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        self.calls.append(command)
        argv = command.argv
        shell = argv[-1] if argv else ""
        # The start wrapper embeds the user's command, so it is matched first.
        starts = "setsid bash -c" in shell and "echo $!" in shell
        if starts or shell.startswith("kill -0 "):
            return self._shell(shell)
        if argv[:1] == ["cat"]:
            return self._exit_file(argv[1])
        if "kill -KILL" in shell or "kill -TERM" in shell:
            return self._signal(shell)
        return (0, "")

    def _shell(self, shell: str) -> tuple[int, str]:
        """Answer the start wrapper (setsid + echo $!) and liveness probes."""
        if "setsid bash -c" in shell and "echo $!" in shell:
            self.last_start_shell = shell
            pid = self.next_pid
            self.next_pid += 1
            self.alive[pid] = True
            return (0, f"{pid}\n")
        if shell.startswith("kill -0 "):
            pid = int(shell.split()[2])
            return (0, "") if self.alive.get(pid, False) else (1, "")
        return (0, "")

    def _exit_file(self, exit_path: str) -> tuple[int, str]:
        """Answer ``cat <exitfile>`` from the recorded exit codes."""
        code = self.exit_codes.get(exit_path.split("/")[-1].replace(".exit", ""))
        if code is None:
            return (1, "No such file")
        return (0, f"{code}\n")

    def _signal(self, shell: str) -> tuple[int, str]:
        """TERM is graceful (ignored when asked, so the service escalates)."""
        self.killed.append(shell)
        if "kill -KILL" in shell or not self.ignore_term:
            for pid in list(self.alive):
                if str(pid) in shell:
                    self.alive[pid] = False
        return (0, "")

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        return RuntimeStatus(instance_id=instance_id, status="running")

    @override
    async def remove_workspace(self, instance_id: str) -> None:
        return None

    @override
    async def stop_workspace(self, instance_id: str) -> None:
        return None


def _last_emit(interface: WebSocketInterface) -> tuple[Any, ...]:
    """Return the arguments of the last emit of the client's emit mock."""
    emit = interface._sio.emit
    assert isinstance(emit, AsyncMock)
    assert emit.await_args is not None
    return emit.await_args.args


def _service_with_workspace(
    runtime: BackgroundRuntime | None = None,
) -> tuple[WorkspaceService, BackgroundRuntime, uuid.UUID]:
    runtime = runtime or BackgroundRuntime()
    state_dir = tempfile.mkdtemp()
    service = WorkspaceService(
        runtime=runtime,
        settings=RunnerSettings(state_dir=state_dir),
    )
    service.configure_desktop_leases(state_dir, "background-test-epoch")
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return service, runtime, workspace_id


async def _start_process(
    service: WorkspaceService,
    workspace_id: uuid.UUID,
    process_id: str,
    command: str,
    **kwargs: Any,
) -> dict[str, Any]:
    """Supply the same explicit paths as the backend's process RPC."""
    launch = BackgroundLaunch(
        process_id=process_id,
        command=command,
        log_path=kwargs.pop("log_path", f"{BACKGROUND_PROCESS_DIR}/{process_id}.log"),
        exit_path=kwargs.pop(
            "exit_path", f"{BACKGROUND_PROCESS_DIR}/{process_id}.exit"
        ),
        **kwargs,
    )
    return await service.background.start_background_process(workspace_id, launch)


class BackgroundServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_happy_path_start_list_get_stop(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        started = await _start_process(
            service, ws_id, "proc-1", "sleep 60", name="sleeper"
        )
        assert started["pid"] == 100
        assert "proc-1.log" in started["log_path"]
        # setsid + env sourcing present in wrapper
        assert "setsid bash -c" in runtime.last_start_shell
        assert "/root/.opencuria-env.sh" in runtime.last_start_shell

        listed = await service.background.list_background_processes(ws_id)
        assert len(listed) == 1
        assert listed[0]["status"] == "running"

        status = await service.background.get_background_status(ws_id, "proc-1")
        assert status["status"] == "running"

        result = await service.background.stop_background_process(ws_id, "proc-1")
        assert result["stopped"]
        assert "proc-1" not in service.background._background_processes.get(ws_id, {})

    async def test_exit_detection_short_lived_process(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "proc-exit", "exit 3")
        pid = service.background._background_processes[ws_id]["proc-exit"].pid
        runtime.alive[pid] = False
        runtime.exit_codes["proc-exit"] = 3
        status = await service.background.get_background_status(ws_id, "proc-exit")
        assert status["status"] == "exited"
        assert status["exit_code"] == 3

    async def test_stop_escalates_to_kill_after_grace(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        runtime.ignore_term = True
        await _start_process(service, ws_id, "proc-k", "sleep 999")
        runtime.exit_codes["proc-k"] = 143
        with unittest.mock.patch(
            "src.services.sessions.background.guest.asyncio.sleep",
            new_callable=AsyncMock,
        ):
            result = await service.background.stop_background_process(ws_id, "proc-k")
        assert result["stopped"]
        assert any("TERM" in cmd for cmd in runtime.killed)
        assert any("KILL" in cmd for cmd in runtime.killed)

    @unittest.skipIf(
        shutil.which("setsid") is None or shutil.which("bash") is None,
        "requires setsid and bash",
    )
    def test_exit_code_survives_shell_terminating_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = str(Path(tmp) / "proc-exit3.log")
            exit_path = str(Path(tmp) / "proc-exit3.exit")
            with unittest.mock.patch(
                "src.services.sessions.background.guest.BACKGROUND_PROCESS_DIR", tmp
            ):
                shell = BackgroundProcessManager._build_background_start_shell(
                    'exit "$RESULT"', log_path, exit_path, {"RESULT": "3"}
                )
            result = run_guest_command_sync(["bash", "-lc", shell], timeout=10)
            assert result.returncode == 0, result.stderr
            deadline = time.time() + 5.0
            content = ""
            while time.time() < deadline:
                try:
                    content = Path(exit_path).read_text().strip()
                except FileNotFoundError:
                    time.sleep(0.05)
                    continue
                if content:
                    break
                time.sleep(0.05)
            assert content == "3"

    async def test_workspace_stop_kills_all(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        service.credentials.remove_workspace_credentials = AsyncMock()
        runtime.stop_workspace = AsyncMock()
        await _start_process(service, ws_id, "p1", "sleep 10")
        await _start_process(service, ws_id, "p2", "sleep 10")
        assert len(service.background._background_processes[ws_id]) == 2
        await service.lifecycle.stop_workspace(ws_id)
        assert ws_id not in service.background._background_processes
        assert runtime.killed

    async def test_unknown_process_id_raises(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        with pytest.raises(ValueError, match="Background process nope not found"):
            await service.background.get_background_status(ws_id, "nope")
        with pytest.raises(ValueError, match="Background process nope not found"):
            await service.background.stop_background_process(ws_id, "nope")

    async def test_empty_command_raises(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        with pytest.raises(ValueError, match="command must not be empty"):
            await _start_process(service, ws_id, "p-empty", "   ")

    async def test_heartbeat_skips_process_probes_for_stopped_workspace(self) -> None:
        """A stopped runtime is definitive; process liveness probes are redundant."""
        service, runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "p-stopped", "sleep 5")
        service.registry._cache[ws_id].status = "exited"
        runtime.commands.reset_mock()

        payload = await service.registry.get_workspace_heartbeat_statuses()

        entry = next(item for item in payload if item["workspace_id"] == str(ws_id))
        assert entry["processes"] == []
        runtime.commands.assert_not_awaited()

    async def test_heartbeat_includes_processes(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "p-hb", "sleep 5")
        payload = await service.registry.get_workspace_heartbeat_statuses()
        entry = next(item for item in payload if item["workspace_id"] == str(ws_id))
        assert "processes" in entry
        assert entry["processes"][0]["process_id"] == "p-hb"
        assert entry["processes"][0]["status"] == "running"

    async def test_remove_workspace_cleans_processes(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "p-rm", "sleep 5")
        await service.lifecycle.remove_workspace(ws_id)
        assert ws_id not in service.background._background_processes

    async def test_restart_replaces_entry_and_stops_old_pid(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "proc-re", "sleep 60")
        old_pid = service.background._background_processes[ws_id]["proc-re"].pid
        assert runtime.alive.get(old_pid)
        await _start_process(
            service,
            ws_id,
            "proc-re",
            "sleep 60",
            log_path=f"{BACKGROUND_PROCESS_DIR}/proc-re_r2.log",
            exit_path=f"{BACKGROUND_PROCESS_DIR}/proc-re_r2.exit",
        )
        assert len(service.background._background_processes[ws_id]) == 1
        entry = service.background._background_processes[ws_id]["proc-re"]
        assert entry.log_path == f"{BACKGROUND_PROCESS_DIR}/proc-re_r2.log"
        assert entry.pid != old_pid
        assert not runtime.alive.get(old_pid)


class BackgroundWebsocketTests(unittest.IsolatedAsyncioTestCase):
    def _interface(self, service) -> WebSocketInterface:
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()
        return interface

    async def test_process_handlers_roundtrip(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        interface = self._interface(service)
        handlers = interface._sio.handlers["/"]

        await handlers["harness:process_start"](
            {
                "workspace_id": str(ws_id),
                "request_id": "r1",
                "process_id": "proc-ws",
                "command": "sleep 30",
                "workdir": "/workspace",
                "env": {},
                "name": "demo",
                "log_path": f"{BACKGROUND_PROCESS_DIR}/proc-ws_r2.log",
                "exit_path": f"{BACKGROUND_PROCESS_DIR}/proc-ws_r2.exit",
                "run_count": 2,
            }
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_start_result"
        assert payload["process_id"] == "proc-ws"
        assert payload["status"] == "running"
        assert payload["log_path"] == f"{BACKGROUND_PROCESS_DIR}/proc-ws_r2.log"
        assert payload["exit_path"] == f"{BACKGROUND_PROCESS_DIR}/proc-ws_r2.exit"
        assert payload["run_count"] == 2
        entry = service.background._background_processes[ws_id]["proc-ws"]
        assert entry.log_path == payload["log_path"]

        await handlers["harness:process_list"](
            {"workspace_id": str(ws_id), "request_id": "r2"}
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_list_result"
        assert len(payload["processes"]) == 1

        await handlers["harness:process_get"](
            {
                "workspace_id": str(ws_id),
                "request_id": "r3",
                "process_id": "proc-ws",
            }
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_get_result"
        assert payload["process"]["status"] == "running"

        await handlers["harness:process_stop"](
            {
                "workspace_id": str(ws_id),
                "request_id": "r4",
                "process_id": "proc-ws",
            }
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_stop_result"
        assert payload["stopped"]

    async def test_process_start_error_has_error_field(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        interface = self._interface(service)
        handlers = interface._sio.handlers["/"]
        await handlers["harness:process_start"](
            {
                "workspace_id": str(ws_id),
                "request_id": "re",
                "process_id": "proc-err",
                "log_path": f"{BACKGROUND_PROCESS_DIR}/proc-err.log",
                "exit_path": f"{BACKGROUND_PROCESS_DIR}/proc-err.exit",
                "command": "   ",
                "workdir": "/workspace",
            }
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_start_result"
        assert "error" in payload

    async def test_process_get_unknown_reports_error(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        interface = self._interface(service)
        handlers = interface._sio.handlers["/"]
        await handlers["harness:process_get"](
            {
                "workspace_id": str(ws_id),
                "request_id": "ru",
                "process_id": "missing",
            }
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_get_result"
        assert "error" in payload


class BackgroundVerifyTests(unittest.IsolatedAsyncioTestCase):
    """Verify/reattach after tracking loss (e.g. runner restart)."""

    def _interface(self, service) -> WebSocketInterface:
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._sio.emit = AsyncMock()
        return interface

    async def test_verify_reattaches_live_process(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        started = await _start_process(service, ws_id, "proc-re", "sleep 60")
        pid = started["pid"]
        # Simulate a runner restart: tracking is gone (in-memory only)
        # but the setsid process lives on inside the workspace.
        service.background._background_processes.pop(ws_id, None)
        assert runtime.alive.get(pid)

        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {
                    "process_id": "proc-re",
                    "pid": pid,
                    "log_path": started["log_path"],
                    "exit_path": started["exit_path"],
                }
            ],
        )
        assert len(results) == 1
        assert results[0]["status"] == "running"
        assert results[0]["pid"] == pid
        # Reattached: status lookups work again without an error.
        status = await service.background.get_background_status(ws_id, "proc-re")
        assert status["status"] == "running"

    async def test_verify_is_idempotent(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        started = await _start_process(service, ws_id, "proc-idem", "sleep 60")
        candidate = {
            "process_id": "proc-idem",
            "pid": started["pid"],
            "log_path": started["log_path"],
            "exit_path": started["exit_path"],
        }
        service.background._background_processes.pop(ws_id, None)
        first = await service.background.verify_and_reattach_background_processes(
            ws_id, [candidate]
        )
        second = await service.background.verify_and_reattach_background_processes(
            ws_id, [candidate]
        )
        assert first[0]["status"] == "running"
        assert second[0]["status"] == "running"
        assert len(service.background._background_processes[ws_id]) == 1

    async def test_verify_exited_reports_exit_code_without_tracking(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        started = await _start_process(service, ws_id, "proc-ex", "exit 3")
        pid = started["pid"]
        runtime.alive[pid] = False
        runtime.exit_codes["proc-ex"] = 3
        service.background._background_processes.pop(ws_id, None)

        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {
                    "process_id": "proc-ex",
                    "pid": pid,
                    "log_path": started["log_path"],
                    "exit_path": started["exit_path"],
                }
            ],
        )
        assert results[0]["status"] == "exited"
        assert results[0]["exit_code"] == 3
        # Dead processes are never reattached.
        assert ws_id not in service.background._background_processes

    async def test_verify_unknown_without_exit_code(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {
                    "process_id": "proc-gone",
                    "pid": 4242,
                    "log_path": f"{BACKGROUND_PROCESS_DIR}/proc-gone.log",
                    "exit_path": f"{BACKGROUND_PROCESS_DIR}/proc-gone.exit",
                }
            ],
        )
        assert results[0]["status"] == "unknown"
        assert results[0]["exit_code"] is None
        assert ws_id not in service.background._background_processes

    async def test_verify_rejects_invalid_process_id_and_pid(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        results = await service.background.verify_and_reattach_background_processes(
            ws_id,
            [
                {"process_id": "../evil", "pid": 100},
                {"process_id": "proc-badpid", "pid": "not-a-pid"},
            ],
        )
        assert results[0]["status"] == "unknown"
        assert "error" in results[0]
        assert results[1]["status"] == "unknown"
        assert "error" in results[1]
        assert ws_id not in service.background._background_processes

    async def test_verify_handler_roundtrip(self) -> None:
        service, _runtime, ws_id = _service_with_workspace()
        started = await _start_process(service, ws_id, "proc-h", "sleep 30")
        service.background._background_processes.pop(ws_id, None)
        interface = self._interface(service)
        handlers = interface._sio.handlers["/"]
        await handlers["harness:process_verify"](
            {
                "workspace_id": str(ws_id),
                "request_id": "rv1",
                "expected": [
                    {
                        "process_id": "proc-h",
                        "pid": started["pid"],
                        "log_path": started["log_path"],
                        "exit_path": started["exit_path"],
                    }
                ],
            }
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_verify_result"
        assert payload["request_id"] == "rv1"
        assert payload["processes"][0]["status"] == "running"

    async def test_verify_handler_rejects_bad_payload(self) -> None:
        service, _runtime, _ws_id = _service_with_workspace()
        interface = self._interface(service)
        handlers = interface._sio.handlers["/"]
        await handlers["harness:process_verify"](
            {"workspace_id": "not-a-uuid", "request_id": "rv-bad", "expected": []}
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_verify_result"
        assert payload["processes"] == []
        assert "error" in payload

    async def test_kill_all_has_term_grace_before_kill(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        runtime.ignore_term = True
        await _start_process(service, ws_id, "p1", "sleep 10")
        await _start_process(service, ws_id, "p2", "sleep 10")
        calls_before = len(runtime.calls)
        with unittest.mock.patch(
            "src.services.sessions.background.guest.asyncio.sleep",
            new_callable=AsyncMock,
        ) as sleep_mock:
            await service.background.kill_all_background_processes(ws_id, reason="test")
        # Grace polling happened (sleeps) before KILL was sent.
        assert sleep_mock.await_count >= 1
        assert any("TERM" in cmd for cmd in runtime.killed)
        assert any("KILL" in cmd for cmd in runtime.killed)
        assert len(runtime.calls) > calls_before
        assert ws_id not in service.background._background_processes

    async def test_kill_all_unknown_workspace_drops_tracking_without_raising(
        self,
    ) -> None:
        """_kill_all stays best-effort when the cache no longer has the id.

        Regression test for the WorkspaceService decomposition (54c0a70):
        the old body used tolerant ``self._cache.get(...)`` /
        ``self._runtimes.get(...)`` lookups, so orphaned tracking
        (workspace evicted by ``sync_from_runtime`` or a double remove)
        logged ``background_processes_kill_skipped`` and dropped the
        tracking. The split must preserve that: no raise, no runtime
        touch, tracking cleared.
        """
        service, runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "p1", "sleep 10")
        assert ws_id in service.background._background_processes
        # Evict the cache entry (e.g. sync_from_runtime dropped it while
        # in-memory background tracking survived the restart window).
        service.registry._cache.pop(ws_id, None)
        calls_before = len(runtime.calls)

        await service.background.kill_all_background_processes(ws_id, reason="test")

        assert ws_id not in service.background._background_processes
        # Nothing left to signal: no runtime probes/kills after eviction.
        assert len(runtime.calls) == calls_before

    async def test_kill_all_propagates_unexpected_lookup_errors(self) -> None:
        """_kill_all does not swallow unexpected errors from the lookups."""
        service, _runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "p1", "sleep 10")

        def _boom(_workspace_id: uuid.UUID):
            raise OSError("store exploded")

        service.background._targets = WorkspaceTargets(_boom, _boom)

        with pytest.raises(OSError, match="store exploded"):
            await service.background.kill_all_background_processes(ws_id, reason="test")

    async def test_remove_workspace_with_evicted_cache_is_rejected(self) -> None:
        """Removal must preserve tracking when physical identity is unavailable."""
        service, runtime, ws_id = _service_with_workspace()
        await _start_process(service, ws_id, "p1", "sleep 10")
        service.registry._cache.pop(ws_id, None)
        calls_before = len(runtime.calls)

        with pytest.raises(RuntimeError, match="physical registry identity"):
            await service.lifecycle.remove_workspace(ws_id)

        assert ws_id in service.background._background_processes
        assert runtime.alive[100]
        assert len(runtime.calls) == calls_before

    async def test_concurrent_same_id_starts_do_not_orphan(self) -> None:
        service, runtime, ws_id = _service_with_workspace()
        await asyncio.gather(
            _start_process(service, ws_id, "proc-race", "sleep 60"),
            _start_process(service, ws_id, "proc-race", "sleep 60"),
        )
        entries = service.background._background_processes[ws_id]
        assert len(entries) == 1
        winner_pid = entries["proc-race"].pid
        # The loser's PID was stopped; only the winner is alive.
        alive_pids = [pid for pid, flag in runtime.alive.items() if flag]
        assert alive_pids == [winner_pid]


@pytest.mark.parametrize("field", ["log_path", "exit_path"])
@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "",
        "/etc/evil.log",
        f"{BACKGROUND_PROCESS_DIR}/../evil.log",
        f"{BACKGROUND_PROCESS_DIR}/nested/evil.log",
        f"{BACKGROUND_PROCESS_DIR}/evil.txt",
    ],
)
async def test_invalid_paths_never_start_or_reattach(
    field: str, invalid: str | None
) -> None:
    """Reject obsolete/malformed payloads before runtime calls or tracking."""
    service, runtime, workspace_id = _service_with_workspace()
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    interface._sio.emit = AsyncMock()
    candidate = {
        "process_id": "proc-invalid",
        "pid": 123,
        "log_path": f"{BACKGROUND_PROCESS_DIR}/proc-invalid.log",
        "exit_path": f"{BACKGROUND_PROCESS_DIR}/proc-invalid.exit",
    }
    if invalid is None:
        candidate.pop(field)
    else:
        candidate[field] = invalid
    await interface._sio.handlers["/"]["harness:process_start"](
        {**candidate, "workspace_id": str(workspace_id), "command": "sleep 60"}
    )
    assert "error" in _last_emit(interface)[1]
    result = await service.background.verify_and_reattach_background_processes(
        workspace_id, [candidate]
    )
    assert result[0]["status"] == "unknown"
    assert "error" in result[0]
    runtime.commands.assert_not_awaited()
    assert not service.background._background_processes
