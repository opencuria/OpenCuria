"""Desktop processes: Xvnc or QEMU display per workspace, geometry and state."""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn, Protocol, runtime_checkable

import structlog

from src.models import DesktopSession, WorkspaceInfo
from src.runtime.base import (
    CLIPBOARD_OUTPUT_LIMIT,
    COMMAND_OUTPUT_LIMIT,
    PROBE_OUTPUT_LIMIT,
    GuestLifecycleChangedError,
    ProcessHandle,
    RuntimeBackend,
)
from src.runtime.json_values import JsonObject
from src.services.capture_fence import CaptureFence
from src.services.workspace_helpers import KeyedLockMap

from .cleanup_pauses import CleanupPauses
from .lease_store import DesktopLeaseStore

logger = structlog.get_logger(__name__)


DESKTOP_DISPLAY = ":1"
DESKTOP_HOME = "/root"

#: X11 clients require an authority file even when Xvnc disables authentication.
DESKTOP_XAUTHORITY_PATH = "/root/.Xauthority"
DEFAULT_DESKTOP_WIDTH = 1920
DEFAULT_DESKTOP_HEIGHT = 1080
MIN_DESKTOP_WIDTH = 800
MAX_DESKTOP_WIDTH = 3840
MIN_DESKTOP_HEIGHT = 600
MAX_DESKTOP_HEIGHT = 2160
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
DESKTOP_STOP_COMMAND = (
    Path(__file__).with_name("desktop_stop.sh").read_text(encoding="utf-8")
)

DESKTOP_SESSION_COMMAND = (
    Path(__file__).with_name("desktop_session.sh").read_text(encoding="utf-8")
)

#: The shared workspace browser launcher, installed on every desktop start.
WORKSPACE_BROWSER_COMMAND = (
    Path(__file__).with_name("workspace_browser.sh").read_text(encoding="utf-8")
)

#: Exit 0 once the exact :1 Xvnc display is gone (bounded ~5 s after SIGTERM).
DESKTOP_STOPPED_PROBE = (
    'i=0; while [ "$i" -lt 20 ]; do '
    "pgrep -f '^(/[^[:space:]]*/)?(X[v]nc|X[t]igervnc) :1([[:space:]]|$)' "
    ">/dev/null || exit 0; i=$((i+1)); sleep 0.25; done; exit 1"
)


#: Desktop status fields announced in heartbeats and lifecycle events.
DesktopState = JsonObject
#: Probe whether a workspace's desktop accepts connections.
LivenessProbe = Callable[[uuid.UUID], Awaitable[bool]]


@runtime_checkable
class QemuDisplayRuntime(Protocol):
    """A runtime that serves some guests' desktops from QEMU's own display."""

    async def desktop_kind(self, instance_id: str) -> str:
        """Return where a guest's desktop is served (``guest`` or ``qemu``)."""
        ...

    def display_client(self, instance_id: str) -> AbstractAsyncContextManager[object]:
        """Yield a negotiated RFB control connection to the display."""
        ...

    async def open_display(
        self, instance_id: str
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open a stream to the guest's display."""
        ...

    async def set_display_size(self, instance_id: str, width: int, height: int) -> bool:
        """Ask the guest to switch its console size (best effort)."""
        ...

    async def guest_clipboard(
        self, instance_id: str, action: str, text: str = "", *, shift: bool = False
    ) -> str:
        """Read, write or copy-and-read the guest console clipboard."""
        ...


@runtime_checkable
class GuestIpRuntime(Protocol):
    """A runtime whose guests the desktop proxy reaches by IP address."""

    def get_guest_ip(self, instance_id: str, workspace_id: str) -> str:
        """Return the guest address used by the runner desktop proxy."""
        ...


def _unconfigured(workspace_id: uuid.UUID) -> NoReturn:
    """Lookup of a desktop manager built without workspace lookups."""
    raise RuntimeError(f"Desktop manager has no workspace lookup for {workspace_id}")


async def _answer(
    workspace_id: uuid.UUID, ask: Callable[[], Awaitable[bool]]
) -> bool | None:
    """Run a liveness probe; ``None`` when it gave no answer.

    A probe that met a planned VM stop or restart is expected and logged
    without a traceback; any other failure is an error.
    """
    try:
        return await ask()
    except GuestLifecycleChangedError:
        logger.info(
            "desktop_session_health_check_skipped",
            workspace_id=str(workspace_id),
            reason="vm_lifecycle_changed",
        )
    except Exception:
        logger.exception(
            "desktop_session_health_check_failed", workspace_id=str(workspace_id)
        )
    return None


@dataclass(frozen=True)
class WorkspaceEndedEvidence:
    """Exact physical identity confirmed by a successful lifecycle operation."""

    workspace_id: uuid.UUID
    instance_id: str
    operation: str


class DesktopProcesses:
    """Start, observe and stop the desktop process of each workspace."""

    def __init__(
        self,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo] = _unconfigured,
        get_runtime: Callable[[uuid.UUID], RuntimeBackend] = _unconfigured,
        lease_store: DesktopLeaseStore | None = None,
        epoch: str | None = None,
        close_owner_streams: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        self._lease_store = lease_store
        self.epoch = epoch or str(uuid.uuid4())

        async def unconfigured_streams(lease_id: str) -> bool:
            del lease_id
            return False

        self.close_owner_streams = close_owner_streams or unconfigured_streams
        self.capture_fence: CaptureFence | None = None
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        self._desktop_sessions: dict[uuid.UUID, DesktopSession] = {}
        # Keep the last incarnation number after a stop, and in the lease store
        # after a restart: within an epoch, generations fence delayed events.
        self._desktop_generations: dict[uuid.UUID, int] = {}
        self._adopted_workspaces: set[uuid.UUID] = set()
        self._maintenance_locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._cleanup_pauses: dict[uuid.UUID, CleanupPauses] = {}
        self._recording_waiters: dict[str, asyncio.Task[int]] = {}
        self._recording_handles: dict[str, tuple[RuntimeBackend, ProcessHandle]] = {}
        # Serialises concurrent viewer/computer-use lifecycle ops per
        # workspace (same never-evict rationale as the background and
        # git lock maps: dropping a lock object while a holder waits
        # would hand the next caller a different lock). ``KeyedLockMap``
        # supplies get-or-create.
        self._desktop_lock_map: KeyedLockMap[uuid.UUID] = KeyedLockMap()

    @property
    def lease_store(self) -> DesktopLeaseStore:
        """Return durable ownership configured before runner requests are accepted."""
        if self._lease_store is None:
            raise RuntimeError("Desktop leases are not configured")
        return self._lease_store

    async def _desktop_lock(self, workspace_id: uuid.UUID) -> asyncio.Lock:
        """Return the serialising lock for one workspace desktop lifecycle.

        The entry is created once and retained for the lifetime of the
        runner process (bounded by ever-seen workspaces; cleared on
        restart). It is never dropped: dropping after release cannot
        observe queued waiters via the public ``asyncio.Lock`` API —
        ``release()`` only schedules the first waiter's wakeup, and the
        waiter sets its locked state later — so a drop in that window
        hands a third caller a different lock object while the woken
        waiter still references the old one, silently breaking
        serialisation. One small in-memory ``asyncio.Lock`` per workspace
        is the accepted trade-off for correctness.

        The map retains locks permanently to preserve serialization.
        """
        return await self._desktop_lock_map.get(workspace_id)

    async def _qemu_display(self, workspace_id: uuid.UUID) -> QemuDisplayRuntime | None:
        """Return the runtime when QEMU serves this workspace's desktop.

        Windows guests show QEMU's own display: there is no desktop process in
        the guest to start, stop or probe, and the clipboard is served by an
        agent in the guest's console session.
        """
        runtime = self._get_runtime(workspace_id)
        if not isinstance(runtime, QemuDisplayRuntime):
            return None
        info = self._get_cached(workspace_id)
        return (
            runtime if await runtime.desktop_kind(info.instance_id) == "qemu" else None
        )

    async def _probe_qemu_display(
        self, runtime: QemuDisplayRuntime, workspace_id: uuid.UUID
    ) -> bool:
        """Whether QEMU's display of the guest completes an RFB handshake.

        Any failure to connect or negotiate means the display is not usable.
        """
        info = self._get_cached(workspace_id)
        try:
            async with runtime.display_client(info.instance_id):
                pass
        except Exception:
            logger.debug("qemu_display_probe_failed", exc_info=True)
            return False
        return True

    async def _is_desktop_session_live(self, workspace_id: uuid.UUID) -> bool:
        """Return whether the cached desktop session still accepts connections."""
        if (runtime := await self._qemu_display(workspace_id)) is not None:
            return await self._probe_qemu_display(runtime, workspace_id)
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        exit_code, _ = await runtime.exec_command_wait(
            info.instance_id,
            [
                "sh",
                "-lc",
                (
                    "if command -v python3 >/dev/null 2>&1; then "
                    'python3 -c "import socket,sys; '
                    "sock=socket.socket(); sock.settimeout(1); "
                    "rc=sock.connect_ex(('127.0.0.1',6901)); sock.close(); "
                    'sys.exit(0 if rc == 0 else 1)"; '
                    "else "
                    "pgrep -f '^(/usr/bin/)?Xvnc :1|^(/usr/bin/)?Xtigervnc :1' "
                    ">/dev/null; "
                    "fi"
                ),
            ],
            env={"HOME": "/root", "DISPLAY": ":1"},
            max_output=PROBE_OUTPUT_LIMIT,
        )
        return exit_code == 0

    def get_desktop_guest_ip(self, workspace_id: uuid.UUID) -> str:
        """Get the upstream IP address for the workspace desktop proxy."""
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if isinstance(runtime, GuestIpRuntime):
            return runtime.get_guest_ip(info.instance_id, str(workspace_id))
        raise RuntimeError("Runtime does not support desktop proxy")

    def _desktop_heartbeat_payload(
        self,
        workspace_id: uuid.UUID,
        session: DesktopSession,
    ) -> DesktopState:
        """Return heartbeat fields for a live desktop session."""
        return {
            "port": session.port,
            "guest_ip": self.get_desktop_guest_ip(workspace_id),
            "viewer": session.viewer_held,
            "computer_use": bool(session.computeruse_run_ids),
            "mcp": session.mcp_active,
            "holder_count": session.holder_count,
            "generation": session.generation,
            "epoch": self.epoch,
        }

    @staticmethod
    def _resolve_desktop_geometry(
        width: int | None = None,
        height: int | None = None,
    ) -> tuple[int, int]:
        """Return a sanitized even framebuffer size for Xvnc."""

        def _coerce(value: int | None, default: int, minimum: int, maximum: int) -> int:
            if value is None:
                return default
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                return default
            if parsed % 2 != 0:
                parsed -= 1
            return max(minimum, min(maximum, parsed))

        return (
            _coerce(width, DEFAULT_DESKTOP_WIDTH, MIN_DESKTOP_WIDTH, MAX_DESKTOP_WIDTH),
            _coerce(
                height, DEFAULT_DESKTOP_HEIGHT, MIN_DESKTOP_HEIGHT, MAX_DESKTOP_HEIGHT
            ),
        )

    @staticmethod
    def _desktop_start_command(width: int, height: int) -> str:
        """Return the shell used to start Xvnc at a fixed geometry.

        The runner writes the managed session script and the shared browser
        launcher on every start, so images need no baked copy. Readiness
        requires X11, Kasm websocket port
        6901, and accessibility activation on the session bus before XFCE
        launches user applications.
        Baked or user-edited xstartup files are retained for standalone VNC use.
        """
        geometry = f"{width}x{height}"
        return (
            "set -e\n"
            "export DISPLAY=:1\n"
            "export HOME=/root\n"
            # Xvnc runs with ``-SecurityTypes None``, but python-Xlib
            # unconditionally opens ``$XAUTHORITY``/``~/.Xauthority`` on
            # connect — every X11 Python client (PyAutoGUI, mouseinfo,
            # pyscreeze, OCR helpers, ...) requires the file to exist.
            # Touch it at start so ``execute`` snippets never die with
            # ``FileNotFoundError: ... '/root/.Xauthority'`` before even
            # connecting (``_desktop_env`` additionally exports
            # ``XAUTHORITY`` explicitly for the same reason).
            "touch /root/.Xauthority\n"
            "mkdir -p /root/.vnc\n"
            "cat >/root/.vnc/opencuria-session <<'OPENCURIA_DESKTOP_SESSION'\n"
            + DESKTOP_SESSION_COMMAND
            + "OPENCURIA_DESKTOP_SESSION\n"
            "chmod +x /root/.vnc/opencuria-session\n"
            "cat >/usr/local/bin/opencuria-browser <<'OPENCURIA_WORKSPACE_BROWSER'\n"
            + WORKSPACE_BROWSER_COMMAND
            + "OPENCURIA_WORKSPACE_BROWSER\n"
            "chmod 755 /usr/local/bin/opencuria-browser\n"
            "/usr/local/bin/opencuria-browser --install\n"
            # Per-start marker: clearing it here guarantees the session runs
            # again after every Xvnc (re)start. It must not persist across
            # starts, otherwise a restarted Xvnc would show an empty desktop.
            "rm -f /root/.vnc/.xstartup-started /root/.vnc/.accessibility-ready\n"
            "rm -f /tmp/.X1-lock /tmp/.X11-unix/X1\n"
            f"/usr/bin/Xvnc :1 -geometry {geometry} -depth 24 "
            "-rfbport 5901 -SecurityTypes None -disableBasicAuth "
            "-websocketPort 6901 -httpd /usr/share/kasmvnc/www "
            "-PublicIP 127.0.0.1 "
            "-interface 0.0.0.0 -AlwaysShared -AcceptKeyEvents "
            "-AcceptPointerEvents -SendCutText -AcceptCutText "
            "-AcceptSetDesktopSize=0 "
            ">>/root/.vnc/server.log 2>&1 &\n"
            "for _ in $(seq 1 120); do\n"
            # The session launches exactly once as soon as the X11 socket
            # exists (desktop does not wait for the 6901 websocket); the
            # loop only returns once 6901 is additionally reachable, so
            # ensure never reports a half-ready Xvnc.
            "  if [ -e /tmp/.X11-unix/X1 ] "
            "&& [ ! -f /root/.vnc/.xstartup-started ]; then\n"
            "    touch /root/.vnc/.xstartup-started\n"
            "    /root/.vnc/opencuria-session >>/root/.vnc/xstartup.log 2>&1 &\n"
            "  fi\n"
            "  if [ -e /tmp/.X11-unix/X1 ] "
            "&& [ -f /root/.vnc/.accessibility-ready ] "
            "&& (echo >/dev/tcp/127.0.0.1/6901) >/dev/null 2>&1; then\n"
            '    echo "Desktop session started on :1 (ws port 6901)"\n'
            "    exit 0\n"
            "  fi\n"
            "  sleep 0.25\n"
            "done\n"
            'echo "Desktop session failed to start" >&2\n'
            "tail -n 50 /root/.vnc/server.log /root/.vnc/xstartup.log >&2 || true\n"
            "exit 1\n"
        )

    def get_desktop_generation(self, workspace_id: uuid.UUID) -> int:
        """Return the current or most recently stopped desktop generation."""
        session = self._desktop_sessions.get(workspace_id)
        return max(
            session.generation if session is not None else 0,
            self._desktop_generations.get(workspace_id, 0),
        )

    async def _next_generation(self, workspace_id: uuid.UUID) -> int:
        """Count a desktop incarnation durably, before anyone learns of it."""
        generation = self.get_desktop_generation(workspace_id) + 1
        if self._lease_store is not None:
            await self._lease_store.record_generation(str(workspace_id), generation)
        self._desktop_generations[workspace_id] = generation
        return generation

    def _tracked(self, workspace_id: uuid.UUID) -> tuple[None, bool, int]:
        """Report no payload, whether a session is tracked, and the generation."""
        return (
            None,
            self._desktop_sessions.get(workspace_id) is not None,
            self.get_desktop_generation(workspace_id),
        )

    async def _confirmed_live(
        self,
        workspace_id: uuid.UUID,
        probe: LivenessProbe,
        *,
        initial_live: bool | None,
    ) -> bool:
        """Confirm liveness; a single negative is re-probed before it counts."""
        if initial_live is None:
            initial_live = await probe(workspace_id)
        # A single negative remains provisional. This confirmation is
        # serialized with acquire/release and applies to the current session.
        return initial_live or await probe(workspace_id)

    async def reconcile_heartbeat_session(
        self,
        workspace_id: uuid.UUID,
        expected_session: DesktopSession | None,
        *,
        workspace_running: bool,
        liveness_probe: LivenessProbe | None = None,
    ) -> tuple[DesktopState | None, bool, int]:
        """Reconcile heartbeat liveness without racing desktop lifecycle work.

        Probe outside the lifecycle lock first so a transient negative cannot
        block a concurrent acquire. Then take the lock, verify the cached
        session identity, and confirm a negative while acquires/releases are
        excluded. Stop-state evidence also prunes only the exact session that
        the registry observed. Probe errors are unknown and preserve tracking.
        """
        probe = liveness_probe or self._is_desktop_session_live
        lock = await self._desktop_lock(workspace_id)
        if not workspace_running:
            async with lock:
                if self._desktop_sessions.get(workspace_id) is expected_session:
                    self._desktop_sessions.pop(workspace_id, None)
                return self._tracked(workspace_id)
        initial_live: bool | None = None
        if expected_session is not None:
            initial_live = await _answer(workspace_id, lambda: probe(workspace_id))
            if initial_live is None:
                async with lock:
                    return self._tracked(workspace_id)
        async with lock:
            current = self._desktop_sessions.get(workspace_id)
            if current is None:
                return self._tracked(workspace_id)
            # The initial probe only describes the expected session. If a
            # lifecycle operation installed a replacement while it ran, probe
            # that replacement under the lock rather than applying stale
            # evidence to it.
            evidence = initial_live if current is expected_session else None
            live = await _answer(
                workspace_id,
                lambda: self._confirmed_live(
                    workspace_id, probe, initial_live=evidence
                ),
            )
            if live is None:
                return None, True, self.get_desktop_generation(workspace_id)
            if live:
                return (
                    self._desktop_heartbeat_payload(workspace_id, current),
                    True,
                    self.get_desktop_generation(workspace_id),
                )
            # The lock keeps this identity stable, but retain the explicit
            # guard so future changes cannot let stale evidence prune a new
            # cache entry.
            if self._desktop_sessions.get(workspace_id) is current:
                self._desktop_sessions.pop(workspace_id, None)
            return self._tracked(workspace_id)

    def get_desktop_state_payload(
        self,
        workspace_id: uuid.UUID,
    ) -> DesktopState | None:
        """Return cache/network fields for desktop lifecycle announcements."""
        session = self._desktop_sessions.get(workspace_id)
        if session is None:
            return None
        return {
            "workspace_id": str(workspace_id),
            "port": session.port,
            "guest_ip": self.get_desktop_guest_ip(workspace_id),
            "viewer": session.viewer_held,
            "computer_use": bool(session.computeruse_run_ids),
            "generation": session.generation,
            "epoch": self.epoch,
            "mcp": session.mcp_active,
            "holder_count": session.holder_count,
        }

    async def _ensure_desktop_process_locked(
        self,
        workspace_id: uuid.UUID,
        *,
        width: int | None = None,
        height: int | None = None,
    ) -> DesktopSession:
        """Ensure the desktop process while holding the workspace lock."""
        existing = self._desktop_sessions.get(workspace_id)
        preserved_viewer = existing.viewer_held if existing is not None else False
        preserved_runs = (
            set(existing.computeruse_run_ids) if existing is not None else set[str]()
        )
        if existing is not None:
            # A replacement keeps counting from the session it replaces.
            self._desktop_generations[workspace_id] = self.get_desktop_generation(
                workspace_id
            )
            if await self._is_desktop_session_live(workspace_id):
                logger.info("desktop_already_running", workspace_id=str(workspace_id))
                return existing
            self._desktop_sessions.pop(workspace_id, None)
            logger.warning(
                "desktop_cached_session_stale",
                workspace_id=str(workspace_id),
            )

        if await self._is_desktop_session_live(workspace_id):
            if (display := await self._qemu_display(workspace_id)) is not None:
                # QEMU's console is always there; a desktop start applies the
                # workspace's desktop size inside the guest session.
                await display.set_display_size(
                    self._get_cached(workspace_id).instance_id,
                    *self._resolve_desktop_geometry(width, height),
                )
            recovered = DesktopSession(
                workspace_id=workspace_id,
                instance_id=self._get_cached(workspace_id).instance_id,
                viewer_held=preserved_viewer,
                computeruse_run_ids=preserved_runs,
                generation=await self._next_generation(workspace_id),
            )
            self._desktop_sessions[workspace_id] = recovered
            logger.info(
                "desktop_session_recovered_on_start",
                workspace_id=str(workspace_id),
                generation=recovered.generation,
            )
            return recovered

        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        resolved_width, resolved_height = self._resolve_desktop_geometry(width, height)

        log = logger.bind(workspace_id=str(workspace_id))
        if await self._qemu_display(workspace_id) is not None:
            # QEMU always shows the console; an unreachable display stays down.
            raise RuntimeError("Failed to start desktop session: display unavailable")

        # Use the runner-owned stop command: image-baked stop scripts may match
        # arbitrary argv text and kill agent transports.
        await runtime.exec_command_wait(
            info.instance_id,
            ["bash", "-lc", DESKTOP_STOP_COMMAND],
            env={"HOME": "/root"},
            max_output=COMMAND_OUTPUT_LIMIT,
        )

        start_command = self._desktop_start_command(resolved_width, resolved_height)
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            ["bash", "-lc", start_command],
            env={"HOME": "/root", "DISPLAY": ":1"},
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            log.error("desktop_start_failed", exit_code=exit_code, output=output)
            raise RuntimeError(f"Failed to start desktop session: {output}")

        session = DesktopSession(
            workspace_id=workspace_id,
            instance_id=info.instance_id,
            viewer_held=preserved_viewer,
            computeruse_run_ids=preserved_runs,
            generation=await self._next_generation(workspace_id),
        )
        self._desktop_sessions[workspace_id] = session
        log.info("desktop_started", port=session.port, generation=session.generation)
        return session

    async def _stop_desktop_process(
        self,
        workspace_id: uuid.UUID,
        *,
        expected_session: DesktopSession,
    ) -> None:
        """Stop the observed Xvnc process and confirm exit before clearing state."""
        log = logger.bind(workspace_id=str(workspace_id))
        if self._desktop_sessions.get(workspace_id) is not expected_session:
            log.warning("desktop_stop_skipped_session_replaced")
            return
        runtime = self._get_runtime(workspace_id)
        info = self._get_cached(workspace_id)
        if await self._qemu_display(workspace_id) is not None:
            # The console belongs to the guest: ending the session only closes
            # the viewer tunnels, it never stops anything inside Windows.
            self._desktop_sessions.pop(workspace_id, None)
            log.info("desktop_stopped")
            return
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            ["bash", "-lc", DESKTOP_STOP_COMMAND],
            max_output=COMMAND_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            log.warning("desktop_stop_nonzero", exit_code=exit_code, output=output)
        # Confirm exit separately before releasing desktop ownership.
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            ["sh", "-lc", DESKTOP_STOPPED_PROBE],
            max_output=PROBE_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            log.warning("desktop_stop_unconfirmed", exit_code=exit_code, output=output)
            raise RuntimeError("Desktop stop was not confirmed")
        self._desktop_sessions.pop(workspace_id, None)
        log.info("desktop_stopped")

    @staticmethod
    def _desktop_env() -> dict[str, str]:
        """Pin X11 commands to the runner's display, home, and authority file."""
        return {
            "HOME": DESKTOP_HOME,
            "DISPLAY": DESKTOP_DISPLAY,
            "XAUTHORITY": DESKTOP_XAUTHORITY_PATH,
        }

    @staticmethod
    def _sanitize_run_id(run_id: str) -> str:
        """Validate a computer-use recording run identifier."""
        if not run_id or not _RUN_ID_RE.match(run_id):
            raise ValueError(f"Invalid run_id: {run_id}")
        return run_id

    async def _exec_desktop_shell(
        self,
        workspace_id: uuid.UUID,
        command: str,
    ) -> tuple[int, str]:
        """Execute a shell command inside the workspace desktop environment."""
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        return await runtime.exec_command_wait(
            info.instance_id,
            ["sh", "-lc", command],
            env=self._desktop_env(),
            max_output=CLIPBOARD_OUTPUT_LIMIT,
        )

    async def _get_desktop_geometry(
        self,
        workspace_id: uuid.UUID,
    ) -> tuple[int, int]:
        """Return desktop width and height for recording."""
        exit_code, output = await self._exec_desktop_shell(
            workspace_id,
            "xdotool getdisplaygeometry 2>/dev/null || echo '1920 1080'",
        )
        if exit_code == 0:
            parts = output.strip().split()
            if len(parts) >= 2:
                try:
                    return int(parts[0]), int(parts[1])
                except ValueError:
                    pass

        return DEFAULT_DESKTOP_WIDTH, DEFAULT_DESKTOP_HEIGHT
