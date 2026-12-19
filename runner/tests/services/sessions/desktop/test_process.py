"""Desktop processes: Xvnc start and stop, liveness, heartbeats, geometry."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import sys
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import structlog.testing
from typing_extensions import override

from src.models import DesktopSession
from src.runtime.base import GuestCommand, GuestLifecycleChangedError, RuntimeBackend
from src.runtime.guest_paths import guest_temp_path
from src.runtime.managed_process import MANAGED_CODE
from src.services.sessions.desktop.process import (
    DESKTOP_SESSION_COMMAND,
    DESKTOP_STOP_COMMAND,
    DESKTOP_STOPPED_PROBE,
    WORKSPACE_BROWSER_COMMAND,
    DesktopProcesses,
)
from tests.support.local_runtime import run_guest_command_sync
from tests.support.runtime import FakeRuntime, running, runtime_of, runtime_with
from tests.support.waiting import eventually_in_thread


def test_desktop_input_validation_and_geometry_bounds() -> None:
    assert DesktopProcesses._sanitize_run_id("run-1") == "run-1"
    for run_id in ("", "bad id!", "../escape"):
        with pytest.raises(ValueError, match="Invalid run_id"):
            DesktopProcesses._sanitize_run_id(run_id)
    assert DesktopProcesses._resolve_desktop_geometry() == (1920, 1080)
    assert DesktopProcesses._resolve_desktop_geometry(1281, 721) == (1280, 720)
    assert DesktopProcesses._resolve_desktop_geometry(1, 99999) == (800, 2160)


def test_desktop_env_pins_xauthority() -> None:
    """Every X11 client resolves auth via the runner-owned file."""
    assert DesktopProcesses._desktop_env() == {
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
        Path(__file__).resolve().parents[5]
        / "backend/apps/runners/scripts/qemu_desktop_session.sh"
    ).read_text()
    image_session = recipe.split("<<'DESKTOP_SESSION'\n", 1)[1].split(
        "\nDESKTOP_SESSION", 1
    )[0]
    assert image_session + "\n" == DESKTOP_SESSION_COMMAND
    assert "exec /root/.vnc/opencuria-session" in recipe


def test_image_browser_launcher_matches_runtime_asset() -> None:
    """Images and every desktop start install the same shared browser launcher."""
    recipe = (
        Path(__file__).resolve().parents[5]
        / "backend/apps/runners/scripts/qemu_desktop_session.sh"
    ).read_text()
    image_launcher = recipe.split("<<'WORKSPACE_BROWSER'\n", 1)[1].split(
        "\nWORKSPACE_BROWSER", 1
    )[0]
    assert image_launcher + "\n" == WORKSPACE_BROWSER_COMMAND
    assert "/usr/local/bin/opencuria-browser --install" in recipe
    command = DesktopProcesses._desktop_start_command(1280, 720)
    assert WORKSPACE_BROWSER_COMMAND in command
    assert command.index("opencuria-browser --install") < command.index("Xvnc :1")


def test_browser_launcher_shares_one_profile_on_a_loopback_devtools_port(
    tmp_path: Path,
) -> None:
    """The launcher opens the shared profile; explicit profiles stay separate."""
    launcher = tmp_path / "opencuria-browser"
    chrome = tmp_path / "chrome"
    chrome.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
    chrome.chmod(0o755)
    launcher.write_text(
        WORKSPACE_BROWSER_COMMAND.replace(
            "/opt/google/chrome/google-chrome", str(chrome)
        ).replace("profile=/workspace/.opencuria/browser", f"profile={tmp_path}/p")
    )
    shared = run_guest_command_sync(["bash", str(launcher), "https://a.test"])
    assert shared.returncode == 0, shared.stderr
    args = shared.stdout.splitlines()
    assert f"--user-data-dir={tmp_path}/p" in args
    assert "--remote-debugging-port=39222" in args
    assert not any(arg.startswith("--remote-debugging-address") for arg in args)
    assert args[-1] == "https://a.test"
    isolated = run_guest_command_sync(
        ["bash", str(launcher), "--user-data-dir=/tmp/test-profile"]
    )
    assert isolated.stdout.splitlines() == ["--user-data-dir=/tmp/test-profile"]
    assert 'PasswordManagerEnabled": false' in WORKSPACE_BROWSER_COMMAND


def test_generated_startup_is_valid_bash(tmp_path: Path) -> None:
    """Heredoc boundaries remain valid when the canonical asset is updated."""
    script = tmp_path / "start.sh"
    script.write_text(DesktopProcesses._desktop_start_command(1280, 720))
    result = run_guest_command_sync(["bash", "-n", str(script)])
    assert result.returncode == 0, result.stderr


def test_start_command_waits_for_x11_socket_and_kasm_port() -> None:
    command = DesktopProcesses._desktop_start_command(1920, 1080)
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


def test_start_refreshes_session_before_launch_and_waits_for_accessibility() -> None:
    """Existing images receive current startup without modifying custom xstartup."""
    command = DesktopProcesses._desktop_start_command(1920, 1080)
    assert DESKTOP_SESSION_COMMAND in command
    assert command.index("cat >/root/.vnc/opencuria-session") < command.index(
        "/usr/bin/Xvnc :1"
    )
    assert "cat >/root/.vnc/xstartup" not in command
    assert (
        "rm -f /root/.vnc/.xstartup-started /root/.vnc/.accessibility-ready" in command
    )
    ready = command.index("&& [ -f /root/.vnc/.accessibility-ready ]")
    assert ready < command.index('echo "Desktop session started')


def test_start_command_creates_xauthority_for_xlib_clients() -> None:
    command = DesktopProcesses._desktop_start_command(1920, 1080)
    assert "touch /root/.Xauthority" in command
    assert command.index("touch /root/.Xauthority") < command.index("/usr/bin/Xvnc :1")


WORKSPACE = uuid.UUID(int=31)


class Guest(FakeRuntime):
    """A Linux guest whose Xvnc display answers the liveness probe while it is up."""

    def __init__(self, *, live: bool = False) -> None:
        self.live = live
        self.start_answer: tuple[int, str] = (0, "Desktop session started")
        self.stop_answer: tuple[int, str] = (0, "")
        self.stopped_answer: tuple[int, str] = (0, "")
        self.geometry_answer: tuple[int, str] = (0, "1280 720\n")
        self.commands: list[GuestCommand] = []

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        assert instance_id == "guest"
        self.commands.append(command)
        script = command.argv[-1]
        if "connect_ex" in script:
            return (0, "") if self.live else (1, "")
        if script == DESKTOP_STOP_COMMAND:
            self.live = False
            return self.stop_answer
        if script == DESKTOP_STOPPED_PROBE:
            return self.stopped_answer
        if "/usr/bin/Xvnc :1 -geometry" in script:
            self.live = self.start_answer[0] == 0
            return self.start_answer
        if "xdotool getdisplaygeometry" in script:
            return self.geometry_answer
        raise AssertionError(f"unexpected guest command {command.argv}")

    def get_guest_ip(self, instance_id: str, workspace_id: str) -> str:
        assert (instance_id, workspace_id) == ("guest", str(WORKSPACE))
        return "172.22.0.2"

    def scripts(self) -> list[str]:
        """Name each guest command by what it does, in order."""
        names = {DESKTOP_STOP_COMMAND: "stop", DESKTOP_STOPPED_PROBE: "confirm"}
        return [
            names.get(c.argv[-1])
            or ("probe" if "connect_ex" in c.argv[-1] else "start")
            for c in self.commands
        ]


def _processes(runtime: RuntimeBackend) -> DesktopProcesses:
    return DesktopProcesses(running("guest"), runtime_of(runtime), epoch="epoch-1")


async def _started(guest: Guest) -> tuple[DesktopProcesses, DesktopSession]:
    """Start a desktop on *guest* and forget the commands that did it."""
    processes = _processes(guest)
    session = await processes._ensure_desktop_process_locked(WORKSPACE)
    guest.commands.clear()
    return processes, session


def _qemu_display(
    *,
    kind: str = "qemu",
    reachable: bool = True,
    set_display_size: AsyncMock | None = None,
) -> FakeRuntime:
    @asynccontextmanager
    async def display_client(instance_id: str) -> AsyncGenerator[object, None]:
        assert instance_id == "guest"
        if not reachable:
            raise OSError("display unavailable")
        yield object()

    return runtime_with(
        desktop_kind=AsyncMock(return_value=kind),
        display_client=display_client,
        open_display=AsyncMock(),
        set_display_size=set_display_size or AsyncMock(return_value=True),
        guest_clipboard=AsyncMock(),
    )


def test_unconfigured_processes_refuse_lookups_and_leases() -> None:
    processes = DesktopProcesses()
    with pytest.raises(RuntimeError, match="no workspace lookup"):
        processes.get_desktop_guest_ip(WORKSPACE)
    with pytest.raises(RuntimeError, match="Desktop leases are not configured"):
        _ = processes.lease_store
    assert DesktopProcesses().epoch != processes.epoch


def test_the_proxy_reaches_guests_by_ip_only_on_capable_runtimes() -> None:
    assert _processes(Guest()).get_desktop_guest_ip(WORKSPACE) == "172.22.0.2"
    with pytest.raises(RuntimeError, match="does not support desktop proxy"):
        _processes(FakeRuntime()).get_desktop_guest_ip(WORKSPACE)


async def test_liveness_asks_the_guest_for_the_kasm_port() -> None:
    guest = Guest(live=True)
    processes = _processes(guest)
    assert await processes._is_desktop_session_live(WORKSPACE)
    guest.live = False
    assert not await processes._is_desktop_session_live(WORKSPACE)
    probe = guest.commands[0]
    assert "('127.0.0.1',6901)" in probe.argv[-1]
    assert probe.env == {"HOME": "/root", "DISPLAY": ":1"}


async def test_a_qemu_display_is_live_when_its_handshake_completes() -> None:
    with structlog.testing.capture_logs() as logs:
        assert await _processes(_qemu_display())._is_desktop_session_live(WORKSPACE)
    assert logs == []
    unreachable = _qemu_display(reachable=False)
    with structlog.testing.capture_logs() as logs:
        assert not await _processes(unreachable)._is_desktop_session_live(WORKSPACE)
    # PY-runner-2: the failed handshake is no longer swallowed silently.
    assert [(e["event"], e["log_level"], e["exc_info"]) for e in logs] == [
        ("qemu_display_probe_failed", "debug", True)
    ]


async def test_a_guest_desktop_on_a_qemu_runtime_uses_the_guest_probe() -> None:
    runtime = _qemu_display(kind="guest")
    runtime._run_command = AsyncMock(return_value=(0, ""))
    assert await _processes(runtime)._is_desktop_session_live(WORKSPACE)
    runtime._run_command.assert_awaited_once()


async def test_a_fresh_start_stops_leftovers_then_starts_at_the_geometry() -> None:
    guest = Guest()
    processes = _processes(guest)
    session = await processes._ensure_desktop_process_locked(
        WORKSPACE, width=1281, height=721
    )
    assert guest.scripts() == ["probe", "stop", "start"]
    assert "-geometry 1280x720" in guest.commands[-1].argv[-1]
    assert (session.instance_id, session.generation) == ("guest", 1)
    assert processes.get_desktop_generation(WORKSPACE) == 1
    assert processes.get_desktop_state_payload(WORKSPACE) == {
        "workspace_id": str(WORKSPACE),
        "port": 6901,
        "guest_ip": "172.22.0.2",
        "viewer": False,
        "computer_use": False,
        "generation": 1,
        "epoch": "epoch-1",
        "mcp": False,
        "holder_count": 0,
    }


async def test_a_failed_start_reports_the_guest_output_and_tracks_nothing() -> None:
    guest = Guest()
    guest.start_answer = (1, "Desktop session failed to start")
    processes = _processes(guest)
    with pytest.raises(RuntimeError, match="Desktop session failed to start"):
        await processes._ensure_desktop_process_locked(WORKSPACE)
    assert processes.get_desktop_state_payload(WORKSPACE) is None
    assert processes.get_desktop_generation(WORKSPACE) == 0


async def test_a_live_tracked_session_is_reused_without_guest_changes() -> None:
    guest = Guest(live=True)
    processes = _processes(guest)
    session = DesktopSession(WORKSPACE, "guest", generation=4)
    processes._desktop_sessions[WORKSPACE] = session
    assert await processes._ensure_desktop_process_locked(WORKSPACE) is session
    assert guest.scripts() == ["probe"]


async def test_a_stale_session_restarts_with_its_owners_and_a_new_generation() -> None:
    guest = Guest()
    processes = _processes(guest)
    stale = DesktopSession(
        WORKSPACE,
        "guest",
        viewer_held=True,
        computeruse_run_ids={"run-1"},
        generation=4,
    )
    processes._desktop_sessions[WORKSPACE] = stale
    session = await processes._ensure_desktop_process_locked(WORKSPACE)
    assert session is not stale
    assert (session.viewer_held, session.computeruse_run_ids) == (True, {"run-1"})
    assert session.generation == 5
    assert guest.scripts() == ["probe", "probe", "stop", "start"]


async def test_an_untracked_live_desktop_is_recovered_without_a_restart() -> None:
    guest = Guest(live=True)
    processes = _processes(guest)
    processes._desktop_generations[WORKSPACE] = 7
    session = await processes._ensure_desktop_process_locked(WORKSPACE)
    assert session.generation == 8
    assert processes._desktop_generations[WORKSPACE] == 8
    assert guest.scripts() == ["probe"]


async def test_a_recovered_qemu_display_gets_the_workspace_size() -> None:
    set_display_size = AsyncMock(return_value=True)
    processes = _processes(_qemu_display(set_display_size=set_display_size))
    session = await processes._ensure_desktop_process_locked(
        WORKSPACE, width=1600, height=901
    )
    assert session.generation == 1
    set_display_size.assert_awaited_once_with("guest", 1600, 900)


async def test_stop_confirms_the_exit_before_forgetting_the_session() -> None:
    guest = Guest()
    processes, session = await _started(guest)
    guest.stop_answer = (1, "pkill reported nothing")
    await processes._stop_desktop_process(WORKSPACE, expected_session=session)
    assert guest.scripts() == ["stop", "confirm"]
    assert processes.get_desktop_state_payload(WORKSPACE) is None
    # The generation outlives the session, so delayed events stay fenced.
    assert processes.get_desktop_generation(WORKSPACE) == 1
    assert (await processes._ensure_desktop_process_locked(WORKSPACE)).generation == 2


async def test_an_unconfirmed_stop_keeps_the_session() -> None:
    guest = Guest()
    guest.stopped_answer = (1, "")
    processes, session = await _started(guest)
    with pytest.raises(RuntimeError, match="Desktop stop was not confirmed"):
        await processes._stop_desktop_process(WORKSPACE, expected_session=session)
    assert processes._desktop_sessions[WORKSPACE] is session


async def test_stop_skips_a_replaced_session_and_never_execs_on_qemu() -> None:
    guest = Guest(live=True)
    processes = _processes(guest)
    current = DesktopSession(WORKSPACE, "guest")
    processes._desktop_sessions[WORKSPACE] = current
    await processes._stop_desktop_process(
        WORKSPACE, expected_session=DesktopSession(WORKSPACE, "guest")
    )
    assert guest.commands == []
    assert processes._desktop_sessions[WORKSPACE] is current
    qemu = _processes(_qemu_display())
    qemu._desktop_sessions[WORKSPACE] = current
    await qemu._stop_desktop_process(WORKSPACE, expected_session=current)
    assert qemu.get_desktop_state_payload(WORKSPACE) is None


async def test_a_heartbeat_of_a_stopped_workspace_forgets_only_the_observed_session() -> (
    None
):
    processes, current = await _started(Guest())
    observed = DesktopSession(WORKSPACE, "guest")
    assert await processes.reconcile_heartbeat_session(
        WORKSPACE, observed, workspace_running=False
    ) == (None, True, 1)
    assert await processes.reconcile_heartbeat_session(
        WORKSPACE, current, workspace_running=False
    ) == (None, False, 1)


async def test_a_heartbeat_reports_a_live_session_and_reprobes_one_negative() -> None:
    processes = _processes(Guest())
    session = DesktopSession(
        WORKSPACE, "guest", computeruse_run_ids={"run-1"}, generation=2, holder_count=1
    )
    processes._desktop_sessions[WORKSPACE] = session
    probe = AsyncMock(side_effect=[False, True])
    payload, tracked, generation = await processes.reconcile_heartbeat_session(
        WORKSPACE, session, workspace_running=True, liveness_probe=probe
    )
    assert (tracked, generation, probe.await_count) == (True, 2, 2)
    assert payload == {
        "port": 6901,
        "guest_ip": "172.22.0.2",
        "viewer": False,
        "computer_use": True,
        "mcp": False,
        "holder_count": 1,
        "generation": 2,
        "epoch": "epoch-1",
    }


async def test_a_heartbeat_without_a_session_reports_the_last_generation() -> None:
    processes = _processes(Guest())
    processes._desktop_generations[WORKSPACE] = 6
    probe = AsyncMock(return_value=True)
    assert await processes.reconcile_heartbeat_session(
        WORKSPACE, None, workspace_running=True, liveness_probe=probe
    ) == (None, False, 6)
    probe.assert_not_awaited()


# The first probe runs for the session the registry observed; without one, the
# only probe confirms under the lifecycle lock.
@pytest.mark.parametrize("observed", [True, False], ids=["first probe", "confirmation"])
@pytest.mark.parametrize(
    ("failure", "logged"),
    [
        (
            RuntimeError("guest agent restarting"),
            ("desktop_session_health_check_failed", "error", True),
        ),
        (
            GuestLifecycleChangedError("SSH lifecycle changed while connecting"),
            ("desktop_session_health_check_skipped", "info", None),
        ),
    ],
    ids=["error", "vm stop or restart"],
)
async def test_a_failing_probe_keeps_the_session(
    observed: bool, failure: Exception, logged: tuple[str, str, bool | None]
) -> None:
    processes = _processes(Guest())
    session = DesktopSession(WORKSPACE, "guest", generation=1)
    processes._desktop_sessions[WORKSPACE] = session
    probe = AsyncMock(side_effect=failure)
    with structlog.testing.capture_logs() as logs:
        assert await processes.reconcile_heartbeat_session(
            WORKSPACE,
            session if observed else None,
            workspace_running=True,
            liveness_probe=probe,
        ) == (None, True, 1)
    assert processes._desktop_sessions[WORKSPACE] is session
    # A planned VM stop or restart is expected: no error, no traceback.
    assert [(e["event"], e["log_level"], e.get("exc_info")) for e in logs] == [logged]


@pytest.mark.parametrize(
    ("answer", "geometry"),
    [
        ((0, "1280 720\n"), (1280, 720)),
        ((0, "2560 1440 extra"), (2560, 1440)),
        ((0, "wide tall"), (1920, 1080)),
        ((0, "1280"), (1920, 1080)),
        ((1, "1280 720"), (1920, 1080)),
    ],
)
async def test_recording_geometry_falls_back_to_full_hd(answer, geometry) -> None:
    guest = Guest()
    guest.geometry_answer = answer
    assert await _processes(guest)._get_desktop_geometry(WORKSPACE) == geometry
    assert guest.commands[0].env == DesktopProcesses._desktop_env()
