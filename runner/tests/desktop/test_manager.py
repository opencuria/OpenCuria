import asyncio
import os
import shlex
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import GuestCommand, RuntimeStatus
from src.runtime.guest_paths import guest_temp_path
from src.runtime.json_values import JsonObject
from src.runtime.managed_process import MANAGED_CODE
from src.service import WorkspaceService
from src.services.sessions.desktop.lease_store import (
    DesktopLeaseStore,
    LeaseIntent,
    LeaseRow,
)
from src.services.sessions.desktop.manager import DesktopManager
from src.services.sessions.desktop.process import (
    DESKTOP_SESSION_COMMAND,
    DESKTOP_STOP_COMMAND,
    DESKTOP_STOPPED_PROBE,
)
from src.services.sessions.streams.intents import StreamIntentStore
from tests.support.local_runtime import run_guest_command_sync
from tests.support.runtime import FakeRuntime
from tests.support.waiting import eventually_in_thread


class DummyRuntime(FakeRuntime):
    def __init__(self) -> None:
        self.desktop_live = False
        self.exec_calls: list[tuple[str, list[str], dict[str, object]]] = []
        self.commands = AsyncMock(side_effect=self._exec_command_wait)
        self.removals = AsyncMock(side_effect=self._remove_workspace)
        self.workspace_status = "running"
        self.removal_started: asyncio.Event | None = None
        self.finish_removal: asyncio.Event | None = None

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        return await self.commands(
            instance_id, command.argv, workdir=command.workdir, env=command.env
        )

    @override
    async def remove_workspace(self, instance_id: str) -> None:
        await self.removals(instance_id)

    async def _exec_command_wait(
        self,
        instance_id: str,
        command: list[str],
        **kwargs: object,
    ) -> tuple[int, str]:
        self.exec_calls.append((instance_id, list(command), kwargs))
        text = " ".join(command)
        if "connect_ex" in text:
            return (0, "alive") if self.desktop_live else (1, "dead")
        if command == ["bash", "-lc", DESKTOP_STOP_COMMAND]:
            self.desktop_live = False
            return 0, "stopped"
        if "/usr/bin/Xvnc :1 -geometry" in text:
            if self.removal_started is not None:
                self.removal_started.set()
            if self.finish_removal is not None:
                await asyncio.wait_for(self.finish_removal.wait(), timeout=5)
            self.desktop_live = True
            return 0, "started"
        return 0, "ok"

    async def _remove_workspace(self, instance_id: str) -> None:
        if self.removal_started is not None:
            self.removal_started.set()
        if self.finish_removal is not None:
            await asyncio.wait_for(self.finish_removal.wait(), timeout=5)
        self.workspace_status = "removed"

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        return RuntimeStatus(instance_id=instance_id, status=self.workspace_status)

    @override
    async def workspace_exists(self, instance_id: str) -> bool:
        return self.workspace_status != "removed"

    def get_guest_ip(self, instance_id: str, workspace_id: str) -> str:
        return "172.22.0.2"


class WorkspaceServiceDesktopTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.runtime = DummyRuntime()
        self.service = WorkspaceService(
            runtime=self.runtime,
            settings=RunnerSettings(state_dir=self.directory.name),
        )
        self.workspace_id = uuid.uuid4()
        self.service.registry._cache[self.workspace_id] = WorkspaceInfo(
            workspace_id=self.workspace_id,
            instance_id="instance-1",
            status="running",
        )
        self.epoch = "desktop-test-epoch"
        self.lease_store = DesktopLeaseStore(self.directory.name)
        self.close_owner_streams = AsyncMock(return_value=True)
        self.service.desktop.configure_leases(
            self.lease_store, self.epoch, self.close_owner_streams
        )

    def intent(
        self,
        lease_id: str,
        *,
        kind: str = "viewer",
        owner_id: str | None = None,
        revision: int = 1,
    ) -> dict[str, object]:
        return {
            "lease_id": lease_id,
            "kind": kind,
            "owner_id": owner_id or lease_id,
            "epoch": self.epoch,
            "revision": revision,
        }

    async def lease(self, lease_id: str) -> LeaseRow:
        row = await self.lease_store.get(lease_id)
        assert row is not None
        return row

    async def reserve(self, intent: dict[str, object]) -> None:
        await self.service.desktop.desktop_action(self.workspace_id, "reserve", intent)

    async def hold(self, intent: dict[str, object]) -> JsonObject:
        await self.reserve(intent)
        return await self.service.desktop.desktop_action(
            self.workspace_id, "hold", intent
        )

    async def test_hold_starts_xvnc_without_remote_resize(self) -> None:
        """A fresh display uses fixed geometry and disables remote resize."""
        await self.hold(
            {
                **self.intent("viewer-lease"),
                "desktop_width": 1280,
                "desktop_height": 720,
            }
        )

        commands = [command for _, command, _ in self.runtime.exec_calls]
        start_command = next(
            command
            for command in commands
            if len(command) > 2 and "-geometry 1280x720" in command[2]
        )
        assert "-geometry 1280x720" in start_command[2]
        assert "-AcceptSetDesktopSize=0" in start_command[2]
        assert "opencuria-desktop-start" not in start_command[2]
        assert ["bash", "-lc", DESKTOP_STOP_COMMAND] in commands

    async def test_start_command_waits_for_x11_socket_and_kasm_port(self) -> None:
        command = self.service.desktop._desktop_start_command(1920, 1080)
        assert guest_temp_path(".X11-unix/X1") in command
        assert "/dev/tcp/127.0.0.1/6901" in command
        assert ".xstartup-started" in command
        assert "-PublicIP 127.0.0.1" in command
        assert command.count("/root/.vnc/opencuria-session >>") == 1
        marker_clear = command.index("rm -f /root/.vnc/.xstartup-started")
        xvnc_launch = command.index("/usr/bin/Xvnc :1")
        xstartup_launch = command.index("/root/.vnc/opencuria-session >>")
        assert marker_clear < xvnc_launch
        assert xvnc_launch < xstartup_launch

    async def test_start_refreshes_session_before_launch_and_waits_for_accessibility(
        self,
    ) -> None:
        """Existing images receive current startup without modifying custom xstartup."""
        command = self.service.desktop._desktop_start_command(1920, 1080)
        assert DESKTOP_SESSION_COMMAND in command
        assert command.index("cat >/root/.vnc/opencuria-session") < command.index(
            "/usr/bin/Xvnc :1"
        )
        assert "cat >/root/.vnc/xstartup" not in command
        assert (
            "rm -f /root/.vnc/.xstartup-started /root/.vnc/.accessibility-ready"
            in command
        )
        ready = command.index("&& [ -f /root/.vnc/.accessibility-ready ]")
        assert ready < command.index('echo "Desktop session started')

    async def test_start_command_creates_xauthority_for_xlib_clients(self) -> None:
        command = self.service.desktop._desktop_start_command(1920, 1080)
        assert "touch /root/.Xauthority" in command
        assert command.index("touch /root/.Xauthority") < command.index(
            "/usr/bin/Xvnc :1"
        )

    async def test_concurrent_managed_holds_start_xvnc_once(self) -> None:
        """Viewer and computer-use owners share one in-flight display start."""
        entered_start = asyncio.Event()
        release_start = asyncio.Event()

        async def exec_command_wait(instance_id, command, **kwargs):
            text = command[2] if len(command) > 2 else " ".join(command)
            if "connect_ex" in text:
                return (0, "alive") if self.runtime.desktop_live else (1, "dead")
            if command == ["bash", "-lc", DESKTOP_STOP_COMMAND]:
                self.runtime.desktop_live = False
                return 0, "stopped"
            if "/usr/bin/Xvnc :1 -geometry" in text:
                entered_start.set()
                await asyncio.wait_for(release_start.wait(), timeout=5)
                self.runtime.desktop_live = True
                return 0, "started"
            return 0, "ok"

        self.runtime.commands.side_effect = exec_command_wait
        viewer = self.intent("viewer-lease", kind="viewer")
        computeruse = self.intent(
            "computeruse-lease", kind="computeruse", owner_id="run-1"
        )
        await self.reserve(viewer)
        viewer_task = asyncio.create_task(
            self.service.desktop.desktop_action(self.workspace_id, "hold", viewer)
        )
        await asyncio.wait_for(entered_start.wait(), timeout=5)

        computeruse_task = asyncio.create_task(self.hold(computeruse))
        await asyncio.sleep(0.05)
        assert not computeruse_task.done()
        release_start.set()
        viewer_result, computeruse_result = await asyncio.gather(
            viewer_task, computeruse_task
        )

        session = self.service.desktop._desktop_sessions[self.workspace_id]
        assert viewer_result["ok"]
        assert computeruse_result["ok"]
        assert session.viewer_held
        assert "run-1" in session.computeruse_run_ids
        assert (await self.lease("viewer-lease"))["state"] == "held"
        assert (await self.lease("computeruse-lease"))["state"] == "held"
        assert (
            sum(
                1
                for call in self.runtime.commands.await_args_list
                if "/usr/bin/Xvnc :1 -geometry" in call.args[1][2]
            )
            == 1
        )

    async def test_release_only_ends_the_matching_managed_owner(self) -> None:
        viewer = self.intent("viewer-lease")
        computeruse = self.intent(
            "computeruse-lease", kind="computeruse", owner_id="run-1"
        )
        await self.hold(viewer)
        await self.hold(computeruse)
        stop_calls = sum(
            command == ["bash", "-lc", DESKTOP_STOP_COMMAND]
            for _, command, _ in self.runtime.exec_calls
        )

        result = await self.service.desktop.desktop_action(
            self.workspace_id, "release", viewer
        )

        assert result["ok"]
        assert result["lease_state"] == "released"
        assert (await self.lease("computeruse-lease"))["state"] == "held"
        assert self.service.desktop._desktop_sessions[
            self.workspace_id
        ].computeruse_run_ids
        self.close_owner_streams.assert_awaited_once_with("viewer-lease")
        assert stop_calls == sum(
            command == ["bash", "-lc", DESKTOP_STOP_COMMAND]
            for _, command, _ in self.runtime.exec_calls
        )

    async def test_heartbeat_stale_negative_does_not_prune_replacement(self) -> None:
        await self.hold(self.intent("viewer-old"))
        old_session = self.service.desktop._desktop_sessions[self.workspace_id]
        initial_probe_started = asyncio.Event()
        finish_initial_probe = asyncio.Event()
        probe_count = 0

        async def heartbeat_probe(workspace_id: uuid.UUID) -> bool:
            nonlocal probe_count
            assert workspace_id == self.workspace_id
            probe_count += 1
            if probe_count == 1:
                initial_probe_started.set()
                await finish_initial_probe.wait()
                return False
            return True

        self.service.registry.desktop_live = heartbeat_probe
        self.service.desktop._is_desktop_session_live = AsyncMock(
            side_effect=[False, True]
        )
        heartbeat = asyncio.create_task(
            self.service.registry.get_workspace_heartbeat_statuses()
        )
        await asyncio.wait_for(initial_probe_started.wait(), timeout=1)

        await self.hold(self.intent("viewer-new", owner_id="new-owner"))
        replacement = self.service.desktop._desktop_sessions[self.workspace_id]
        assert replacement is not old_session
        finish_initial_probe.set()
        payload = await heartbeat

        assert self.service.desktop._desktop_sessions[self.workspace_id] is replacement
        assert payload[0]["desktop"] is not None
        assert payload[0]["desktop_session_tracked"]
        assert payload[0]["desktop"]["viewer"]
        assert probe_count == 2

    async def test_heartbeat_probe_exception_preserves_cached_session(self) -> None:
        await self.hold(self.intent("viewer-lease"))
        session = self.service.desktop._desktop_sessions[self.workspace_id]
        probes = AsyncMock(side_effect=RuntimeError("transient runtime error"))
        self.service.registry.desktop_live = probes

        payload = await self.service.registry.get_workspace_heartbeat_statuses()

        assert self.service.desktop._desktop_sessions[self.workspace_id] is session
        assert payload[0]["desktop_session_tracked"]
        assert payload[0]["desktop"] is None
        probes.assert_awaited_once_with(self.workspace_id)

    async def test_heartbeat_confirmed_stop_prunes_stale_session(self) -> None:
        await self.hold(self.intent("viewer-lease"))
        generation = self.service.desktop.get_desktop_generation(self.workspace_id)
        self.service.registry.desktop_live = AsyncMock(return_value=False)

        payload = await self.service.registry.get_workspace_heartbeat_statuses()

        assert payload[0]["desktop"] is None
        assert not payload[0]["desktop_session_tracked"]
        assert payload[0]["desktop_generation"] == generation
        assert self.workspace_id not in self.service.desktop._desktop_sessions
        assert self.service.registry.desktop_live.await_count == 2

    async def test_recovery_repairs_leases_without_pruning_cached_session(self) -> None:
        session = DesktopSession(self.workspace_id, "instance-1", generation=5)
        self.service.desktop._desktop_sessions[self.workspace_id] = session
        self.service.desktop._desktop_generations[self.workspace_id] = 5
        self.runtime.commands.reset_mock()

        await self.service.recover_desktop_sessions_from_runtime()

        assert self.service.desktop._desktop_sessions[self.workspace_id] is session
        assert self.service.desktop.get_desktop_generation(self.workspace_id) == 5
        self.runtime.commands.assert_not_awaited()

    async def test_stale_session_restart_increments_generation(self) -> None:
        stale = DesktopSession(
            workspace_id=self.workspace_id,
            instance_id="instance-1",
            generation=3,
        )
        self.service.desktop._desktop_sessions[self.workspace_id] = stale

        await self.hold(self.intent("viewer-lease"))
        session = self.service.desktop.get_desktop_session(self.workspace_id)

        assert session is not None
        assert session is not stale
        assert session.generation == 4
        assert self.service.desktop._desktop_sessions[self.workspace_id] is session

    async def test_remove_waits_for_physical_disposal_before_forgetting_workspace(
        self,
    ) -> None:
        self.service.streams.close_workspace_streams = AsyncMock(return_value=0)
        self.service.streams.intent_store = StreamIntentStore(self.directory.name)
        self.service.streams.lease_store = self.lease_store
        self.service.streams.epoch = self.epoch
        self.service.background.kill_all_background_processes = AsyncMock()
        self.close_owner_streams.return_value = False
        confirmed = AsyncMock(wraps=self.service.streams.confirm_workspace_ended)
        self.service.streams.confirm_workspace_ended = confirmed
        owner = self.intent("remove-owner")
        await self.hold(owner)
        self.runtime.removal_started = asyncio.Event()
        self.runtime.finish_removal = asyncio.Event()

        removal = asyncio.ensure_future(
            self.service.lifecycle.remove_workspace(self.workspace_id)
        )
        await asyncio.wait_for(self.runtime.removal_started.wait(), timeout=1)
        assert self.workspace_id in self.service.registry._cache
        assert (await self.lease("remove-owner"))["state"] == "closing"

        self.runtime.finish_removal.set()
        await asyncio.wait_for(removal, timeout=5)

        confirmed.assert_awaited_once_with(self.workspace_id, "instance-1")
        assert self.workspace_id not in self.service.registry._cache
        assert self.runtime.workspace_status == "removed"
        assert (await self.lease("remove-owner"))["state"] == "expired"

    async def test_remove_requires_physical_registry_identity(self) -> None:
        with pytest.raises(
            RuntimeError,
            match="Managed workspace removal requires physical registry identity",
        ):
            await self.service.lifecycle.remove_workspace(uuid.uuid4())
        self.runtime.removals.assert_not_awaited()

    async def test_failed_physical_confirmation_keeps_registry_identity(self) -> None:
        self.service.streams.close_workspace_streams = AsyncMock(return_value=0)
        self.service.background.kill_all_background_processes = AsyncMock()
        self.service.streams.confirm_workspace_ended = AsyncMock(return_value=False)

        with pytest.raises(RuntimeError, match="physical disposal confirmation failed"):
            await self.service.lifecycle.remove_workspace(self.workspace_id)

        assert self.workspace_id in self.service.registry._cache
        self.runtime.removals.assert_awaited_once_with("instance-1")


def test_desktop_input_validation_and_geometry_bounds() -> None:
    assert DesktopManager._sanitize_run_id("run-1") == "run-1"
    for run_id in ("", "bad id!", "../escape"):
        with pytest.raises(ValueError, match="Invalid run_id"):
            DesktopManager._sanitize_run_id(run_id)
    assert DesktopManager._resolve_desktop_geometry() == (1920, 1080)
    assert DesktopManager._resolve_desktop_geometry(1281, 721) == (1280, 720)
    assert DesktopManager._resolve_desktop_geometry(1, 99999) == (800, 2160)


class ActionRuntime(FakeRuntime):
    """Runtime double for desktop action tests: guest commands go to a mock."""

    def __init__(self) -> None:
        self.commands = AsyncMock()

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        return await self.commands(instance_id, command.argv)


def _workspace_id(service: WorkspaceService) -> uuid.UUID:
    return next(iter(service.registry._cache))


def _runtime(service: WorkspaceService) -> ActionRuntime:
    runtime = service.registry.get_runtime(_workspace_id(service))
    assert isinstance(runtime, ActionRuntime)
    return runtime


@pytest.fixture
def service(tmp_path) -> WorkspaceService:
    runtime = ActionRuntime()
    svc = WorkspaceService(
        runtime=runtime, settings=RunnerSettings(state_dir=str(tmp_path))
    )
    svc.configure_desktop_leases(str(tmp_path), "desktop-test-epoch")
    workspace_id = uuid.uuid4()
    svc.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return svc


@pytest.mark.parametrize("action", ["hold", "release"])
async def test_ownership_actions_require_lease_identity(service, action) -> None:
    with pytest.raises(ValueError, match="lease_id is required"):
        await service.desktop.desktop_action(_workspace_id(service), action)
    _runtime(service).commands.assert_not_awaited()


@pytest.mark.asyncio
async def test_record_start_rejects_path_outside_workspace_for_durable_owner(
    service: WorkspaceService,
) -> None:
    workspace_id = _workspace_id(service)
    lease_id = "computeruse-lease"
    await service.desktop.lease_store.reserve(
        LeaseIntent(
            str(workspace_id),
            "instance-1",
            lease_id,
            "computeruse",
            "run-1",
            service.desktop.epoch,
            1,
        ),
        180,
    )
    _runtime(service).commands.return_value = (0, "alive")

    with pytest.raises(ValueError, match="/workspace"):
        await service.desktop.desktop_action(
            workspace_id,
            "record_start",
            {"lease_id": lease_id, "run_id": "run-1", "path": "/etc/passwd"},
        )

    assert await service.desktop.lease_store.recordings(lease_id) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["bogus", "screenshot", "display_info", "execute"])
async def test_unknown_action_raises(service: WorkspaceService, action: str) -> None:
    _runtime(service).commands.return_value = (0, "alive")

    with pytest.raises(ValueError, match=f"Unknown desktop action: {action}"):
        await service.desktop.desktop_action(_workspace_id(service), action)
    _runtime(service).commands.assert_not_awaited()


async def test_desktop_env_pins_xauthority(
    service: WorkspaceService,
) -> None:
    """Every X11 client resolves auth via the runner-owned file."""
    assert service.desktop._desktop_env() == {
        "HOME": "/root",
        "DISPLAY": ":1",
        "XAUTHORITY": "/root/.Xauthority",
    }


async def named_process(name: str) -> asyncio.subprocess.Process:
    """Launch a harmless process with the argv used by a desktop executable."""
    process = await asyncio.create_subprocess_exec(
        "bash", "-c", 'exec -a "$1" sleep 30', "desktop-test", name
    )

    def renamed() -> bool:
        cmdline = Path(f"/proc/{process.pid}/cmdline").read_bytes()
        return cmdline.startswith(name.encode() + b"\0")

    if not await eventually_in_thread(renamed, timeout=2):
        process.terminate()
        await process.wait()
        raise asyncio.TimeoutError(f"{name!r} did not start")
    return process


@pytest.mark.asyncio
async def test_desktop_cleanup_preserves_agent_wrappers_and_other_displays(
    tmp_path: Path,
) -> None:
    """Actual pgrep kills :1 desktop processes, preserving argv containing profile."""
    pgrep = shutil.which("pgrep")
    if not pgrep:
        pytest.skip("pgrep is required for the desktop process regression")
    processes: list[asyncio.subprocess.Process] = []
    try:
        agent = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            MANAGED_CODE,
        )
        processes.append(agent)
        processes.extend(
            [
                await named_process(name)
                for name in [
                    "rofi",
                    "/usr/bin/Xvnc :1",
                    "/usr/bin/openbox",
                    "/usr/bin/Xvnc :10",
                ]
            ]
        )

        # Use real pgrep semantics but restrict every signal to our fixtures.
        # A fake rm keeps the production script away from host X11 lock files.
        commands = tmp_path / "bin"
        commands.mkdir()
        filtered_pgrep = commands / "pgrep"
        filtered_pgrep.write_text(
            "#!/bin/sh\n"
            "desktop_no_match=1\n"
            f'for pid in $({shlex.quote(pgrep)} "$@"); do\n'
            '  case ":$DESKTOP_TEST_PIDS:" in\n'
            '    *":$pid:"*) printf "%s\\n" "$pid"; desktop_no_match=0;;\n'
            "  esac\n"
            "done\n"
            'exit "$desktop_no_match"\n'
        )
        filtered_pgrep.chmod(0o755)
        (commands / "rm").write_text("#!/bin/sh\nexit 0\n")
        (commands / "rm").chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{commands}:/usr/bin:/bin",
            "DESKTOP_TEST_PIDS": ":".join(str(p.pid) for p in processes),
        }

        # Establish the original failure against the real managed wrapper text.
        probe = await asyncio.create_subprocess_exec(
            str(filtered_pgrep),
            "-f",
            "rofi",
            env=env,
            stdout=asyncio.subprocess.PIPE,
        )
        matched, _ = await probe.communicate()
        assert str(agent.pid) in matched.decode().splitlines()

        stop = await asyncio.create_subprocess_exec(
            "bash", "-c", DESKTOP_STOP_COMMAND, env=env
        )
        assert await asyncio.wait_for(stop.wait(), 2) == 0
        for target in processes[1:-1]:
            assert await asyncio.wait_for(target.wait(), 2) == -15
        assert agent.returncode is None
        assert processes[-1].returncode is None
        confirm = await asyncio.create_subprocess_exec(
            "sh", "-c", DESKTOP_STOPPED_PROBE, env=env
        )
        assert await asyncio.wait_for(confirm.wait(), 2) == 0
    finally:
        for process in processes:
            if process.returncode is None:
                process.terminate()
        await asyncio.gather(*(p.wait() for p in processes))


def test_image_session_matches_runtime_asset() -> None:
    """A standalone VNC launch receives identical accessibility initialization."""
    recipe = (
        Path(__file__).resolve().parents[3]
        / "backend/apps/runners/scripts/qemu_desktop_session.sh"
    ).read_text()
    image_session = recipe.split("<<'DESKTOP_SESSION'\n", 1)[1].split(
        "\nDESKTOP_SESSION", 1
    )[0]
    assert image_session + "\n" == DESKTOP_SESSION_COMMAND
    assert "exec /root/.vnc/opencuria-session" in recipe


def test_generated_startup_is_valid_bash(tmp_path: Path) -> None:
    """Heredoc boundaries remain valid when the canonical asset is updated."""
    script = tmp_path / "start.sh"
    script.write_text(DesktopManager._desktop_start_command(1280, 720))
    result = run_guest_command_sync(["bash", "-n", str(script)])
    assert result.returncode == 0, result.stderr
