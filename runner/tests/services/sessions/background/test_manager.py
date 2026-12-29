"""Tests for background process management (service + websocket)."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.interfaces.websocket.interface import WebSocketInterface
from src.services.sessions.background.guest import (
    BACKGROUND_PROCESS_DIR,
)
from src.services.sessions.background.manager import BackgroundProcessManager
from tests.services.sessions.background.background_fixtures import (
    service_with_workspace,
    start_process,
)
from tests.support.interface import make_interface
from tests.support.local_runtime import run_guest_command_sync
from tests.support.waiting import wait_until


def _last_emit(interface: WebSocketInterface) -> tuple[Any, ...]:
    """Return the arguments of the last emit of the client's emit mock."""
    emit = interface._sio.emit
    assert isinstance(emit, AsyncMock)
    assert emit.await_args is not None
    return emit.await_args.args


class BackgroundServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_happy_path_start_list_get_stop(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        started = await start_process(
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
        service, runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "proc-exit", "exit 3")
        pid = service.background._background_processes[ws_id]["proc-exit"].pid
        runtime.alive[pid] = False
        runtime.exit_codes["proc-exit"] = 3
        status = await service.background.get_background_status(ws_id, "proc-exit")
        assert status["status"] == "exited"
        assert status["exit_code"] == 3

    async def test_stop_escalates_to_kill_after_grace(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        runtime.ignore_term = True
        await start_process(service, ws_id, "proc-k", "sleep 999")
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

            def exit_code() -> str:
                try:
                    return Path(exit_path).read_text().strip()
                except FileNotFoundError:
                    return ""

            assert wait_until(lambda: bool(exit_code()))
            assert exit_code() == "3"

    def test_a_repeated_start_finds_the_process_of_the_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp) / "runs"
            with unittest.mock.patch(
                "src.services.sessions.background.guest.BACKGROUND_PROCESS_DIR", tmp
            ):
                shell = BackgroundProcessManager._build_background_start_shell(
                    f"echo x >> {runs}; exit 3", f"{tmp}/p_r1.log", f"{tmp}/p_r1.exit"
                )
            starts = [run_guest_command_sync(["sh", "-lc", shell]) for _ in "ab"]
            assert starts[0].stdout == starts[1].stdout
            assert int(starts[0].stdout) > 0
            assert wait_until((Path(tmp) / "p_r1.exit").exists)
            assert runs.read_text() == "x\n"

    def test_what_an_earlier_release_started_is_not_started_again(self) -> None:
        """Up to v1.0-dev.4 a start left its log, but not its PID."""
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "p_r1.log"
            log.write_text("started\n")
            with unittest.mock.patch(
                "src.services.sessions.background.guest.BACKGROUND_PROCESS_DIR", tmp
            ):
                shell = BackgroundProcessManager._build_background_start_shell(
                    "echo again", str(log), f"{tmp}/p_r1.exit"
                )
            start = run_guest_command_sync(["sh", "-lc", shell])
            assert start.returncode != 0
            assert "cut off" in start.stdout
            assert log.read_text() == "started\n"

    async def test_workspace_stop_kills_all(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        service.credentials.remove_workspace_credentials = AsyncMock()
        runtime.stop_workspace = AsyncMock()
        await start_process(service, ws_id, "p1", "sleep 10")
        await start_process(service, ws_id, "p2", "sleep 10")
        assert len(service.background._background_processes[ws_id]) == 2
        await service.lifecycle.stop_workspace(ws_id)
        assert ws_id not in service.background._background_processes
        assert runtime.killed

    async def test_unknown_process_id_raises(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        with pytest.raises(ValueError, match="Background process nope not found"):
            await service.background.get_background_status(ws_id, "nope")
        with pytest.raises(ValueError, match="Background process nope not found"):
            await service.background.stop_background_process(ws_id, "nope")

    async def test_empty_command_raises(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        with pytest.raises(ValueError, match="command must not be empty"):
            await start_process(service, ws_id, "p-empty", "   ")

    async def test_heartbeat_skips_process_probes_for_stopped_workspace(self) -> None:
        """A stopped runtime is definitive; process liveness probes are redundant."""
        service, runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "p-stopped", "sleep 5")
        service.registry._cache[ws_id].status = "exited"
        runtime.commands.reset_mock()

        payload = await service.registry.get_workspace_heartbeat_statuses()

        entry = next(item for item in payload if item["workspace_id"] == str(ws_id))
        assert entry["processes"] == []
        runtime.commands.assert_not_awaited()

    async def test_heartbeat_includes_processes(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "p-hb", "sleep 5")
        payload = await service.registry.get_workspace_heartbeat_statuses()
        entry = next(item for item in payload if item["workspace_id"] == str(ws_id))
        assert "processes" in entry
        assert entry["processes"][0]["process_id"] == "p-hb"
        assert entry["processes"][0]["status"] == "running"

    async def test_remove_workspace_cleans_processes(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "p-rm", "sleep 5")
        await service.lifecycle.remove_workspace(ws_id)
        assert ws_id not in service.background._background_processes

    async def test_restart_replaces_entry_and_stops_old_pid(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "proc-re", "sleep 60")
        old_pid = service.background._background_processes[ws_id]["proc-re"].pid
        assert runtime.alive.get(old_pid)
        await start_process(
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
        service, _runtime, ws_id = service_with_workspace()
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
        service, _runtime, ws_id = service_with_workspace()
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
        service, _runtime, ws_id = service_with_workspace()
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

    async def test_verify_handler_roundtrip(self) -> None:
        service, _runtime, ws_id = service_with_workspace()
        started = await start_process(service, ws_id, "proc-h", "sleep 30")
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
        service, _runtime, _ws_id = service_with_workspace()
        interface = self._interface(service)
        handlers = interface._sio.handlers["/"]
        await handlers["harness:process_verify"](
            {"workspace_id": "not-a-uuid", "request_id": "rv-bad", "expected": []}
        )
        event, payload = _last_emit(interface)
        assert event == "harness:process_verify_result"
        assert payload["processes"] == []
        assert "error" in payload

    async def test_remove_workspace_with_evicted_cache_is_rejected(self) -> None:
        """Removal must preserve tracking when physical identity is unavailable."""
        service, runtime, ws_id = service_with_workspace()
        await start_process(service, ws_id, "p1", "sleep 10")
        service.registry._cache.pop(ws_id, None)
        calls_before = len(runtime.calls)

        with pytest.raises(RuntimeError, match="physical registry identity"):
            await service.lifecycle.remove_workspace(ws_id)

        assert ws_id in service.background._background_processes
        assert runtime.alive[100]
        assert len(runtime.calls) == calls_before

    async def test_concurrent_same_id_starts_do_not_orphan(self) -> None:
        service, runtime, ws_id = service_with_workspace()
        runs = [f"{BACKGROUND_PROCESS_DIR}/proc-race_r{run}.exit" for run in (1, 2)]
        await asyncio.gather(
            *(
                start_process(service, ws_id, "proc-race", "sleep 60", exit_path=run)
                for run in runs
            )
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
    service, runtime, workspace_id = service_with_workspace()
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
        {
            **candidate,
            "workspace_id": str(workspace_id),
            "request_id": "r1",
            "command": "sleep 60",
        }
    )
    assert "error" in _last_emit(interface)[1]
    result = await service.background.verify_and_reattach_background_processes(
        workspace_id, [candidate]
    )
    assert result[0]["status"] == "unknown"
    assert "error" in result[0]
    runtime.commands.assert_not_awaited()
    assert not service.background._background_processes
