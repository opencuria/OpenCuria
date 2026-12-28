"""Guest-side primitives of background processes: paths, start shell, signals."""

from __future__ import annotations

import asyncio
import re
import shlex
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TypeAlias

import structlog

from src.generated import realtime_runner as protocol
from src.runtime.base import PROBE_OUTPUT_LIMIT, RuntimeBackend
from src.runtime.json_values import JsonObject
from src.runtime.stream_wrapper import validated_env
from src.services.capture_fence import CaptureFence
from src.services.credentials import WORKSPACE_CREDENTIAL_ENV_FILE
from src.services.workspace_helpers import KeyedLockMap
from src.services.workspace_targets import WorkspaceTargets

logger = structlog.get_logger(__name__)


BACKGROUND_PROCESS_DIR = "/workspace/.opencuria/processes"
_BACKGROUND_PROCESS_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

BACKGROUND_STOP_GRACE_S = 2.0
BACKGROUND_STOP_POLL_S = 0.2
#: Max candidate entries accepted by a single process_verify request (realtime
#: contract).
#: Bounds per-request exec probes (one kill -0 + at most one cat per
#: candidate) so a hostile/misbehaving backend cannot fan out
#: unbounded workspace execs.
BACKGROUND_VERIFY_MAX_ENTRIES = protocol.PROCESS_VERIFY_MAX_ENTRIES
#: Processes per status probe: bounds argv and output without opening
#: concurrent SSH channels.
BACKGROUND_STATUS_BATCH_SIZE = 100

#: What a start says whose command an earlier one may have started already.
_CUT_OFF = shlex.quote("An earlier start was cut off, and its process may still run")

#: One process status as reported to the backend.
ProcessStatus: TypeAlias = JsonObject


@dataclass
class BackgroundProcess:
    """Detached background process tracked in memory (runner owns liveness)."""

    process_id: str
    workspace_id: uuid.UUID
    pid: int
    command: str
    workdir: str
    log_path: str
    exit_path: str
    name: str = ""
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class BackgroundLaunch:
    """A process to start: command, working directory, environment and files."""

    process_id: str
    command: str
    log_path: str
    exit_path: str
    workdir: str = "/workspace"
    #: May carry credentials: never part of a repr.
    env: dict[str, str] | None = field(default=None, repr=False)
    name: str = ""


def status_dict(
    process_id: str,
    status: str,
    exit_code: int | None,
    pid: int | None,
    error: str | None = None,
) -> ProcessStatus:
    """Build one background status dict (single canonical shape).

    Used by :meth:`BackgroundProcessManager._background_status_locked`
    and the verify-and-reattach paths so every ``running`` / ``exited`` /
    ``unknown`` dict has identical keys/values. ``error`` is included
    only when set.
    """
    result: ProcessStatus = {
        "process_id": process_id,
        "status": status,
        "exit_code": exit_code,
        "pid": pid,
    }
    if error is not None:
        result["error"] = error
    return result


def liveness_test(pid: str, exit_path: str) -> str:
    """Return the shell test whether a PID still is the process of an exit file.

    A PID is given to other programs once its process ended, above all after a
    reboot, but every process started here names its exit file in its command line.
    Where the guest shows none, the PID has to do. Both arguments are shell words.
    """
    line = f"/proc/{pid}/cmdline"
    return (
        f"kill -0 {pid} 2>/dev/null && "
        f"{{ [ ! -r {line} ] || grep -qF -- {exit_path} {line} 2>/dev/null; }}"
    )


class BackgroundGuest:
    """Track background processes and drive them inside the guest."""

    def __init__(
        self,
        targets: WorkspaceTargets,
        credential_env_file: str = WORKSPACE_CREDENTIAL_ENV_FILE,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self._targets = targets
        self._credential_env_file = credential_env_file
        self._background_processes: dict[uuid.UUID, dict[str, BackgroundProcess]] = {}
        self._background_lock = asyncio.Lock()
        # Serialises concurrent starts of the same process_id so two
        # parallel starts cannot orphan each other's PID (last-writer-wins
        # on the tracking dict would leak the loser's process). Entries are
        # retained for the runner lifetime (bounded by ever-seen
        # workspace/process ids, cleared on restart) — same rationale as
        # the desktop locks: dropping a lock object while a holder waits
        # would hand the next caller a different lock.
        self._background_start_lock_map: KeyedLockMap[tuple[uuid.UUID, str]] = (
            KeyedLockMap()
        )

    @staticmethod
    def _sanitize_background_file_path(value: object, suffix: str) -> str:
        """Require a log/exit file directly inside the process directory."""
        cleaned = value.strip() if isinstance(value, str) else ""
        prefix = BACKGROUND_PROCESS_DIR.rstrip("/") + "/"
        basename = cleaned.removeprefix(prefix)
        if (
            not cleaned.startswith(prefix)
            or ".." in basename
            or not basename.endswith(suffix)
            or not _BACKGROUND_PROCESS_ID_RE.fullmatch(basename)
        ):
            raise ValueError(f"Invalid background {suffix} path")
        return cleaned

    @staticmethod
    def sanitize_process_id(process_id: str) -> str:
        """Validate a backend-assigned background process id."""
        cleaned = (process_id or "").strip()
        if not cleaned or not _BACKGROUND_PROCESS_ID_RE.match(cleaned):
            raise ValueError(f"Invalid process_id: {process_id!r}")
        return cleaned

    @staticmethod
    def _build_background_start_shell(
        command: str,
        log_path: str,
        exit_path: str,
        extra_env: dict[str, str] | None = None,
        credential_env_file: str = WORKSPACE_CREDENTIAL_ENV_FILE,
    ) -> str:
        """Build a detached start shell for a background process.

        The wrapper sources the persistent credential env file, applies
        per-process env overrides, then runs the command detached via
        ``setsid`` and records the exit code in *exit_path*.

        The command runs in a subshell so shell-terminating commands
        (e.g. ``exit 3``) only terminate the subshell and the outer
        shell still writes ``$?`` to the exit file.

        A repeated start echoes the PID that the first one left next to the
        exit file, which belongs to this one run of the process. A log without a
        PID was left by a runner that did not write the PID down: that start is not
        made again.

        ``credential_env_file`` defaults to the runner guest path; manager
        calls pass the configured ``self._credential_env_file``.
        """
        pid_path = shlex.quote(f"{exit_path.removesuffix('.exit')}.pid")
        env_assignments = " ".join(
            f"{key}={shlex.quote(value)}"
            for key, value in validated_env(extra_env).items()
        )
        source = (
            f"if [ -f {shlex.quote(credential_env_file)} ]; then "
            f". {shlex.quote(credential_env_file)}; fi"
        )
        if env_assignments:
            runner_cmd = f"{source}; export {env_assignments}; ( {command} )"
        else:
            runner_cmd = f"{source}; ( {command} )"
        return (
            f"mkdir -p {shlex.quote(BACKGROUND_PROCESS_DIR)} && "
            f"{{ cat {pid_path} 2>/dev/null || "
            f"{{ if [ -e {shlex.quote(log_path)} ]; then echo {_CUT_OFF}; exit 1; fi; "
            f"rm -f {shlex.quote(exit_path)}; "
            f"setsid bash -c {shlex.quote(runner_cmd + '; echo $? > ' + exit_path)}"
            f" > {shlex.quote(log_path)} 2>&1 < /dev/null & "
            f"echo $! > {pid_path}; echo $!; }}; }}"
        )

    async def _is_running(
        self, runtime: RuntimeBackend, instance_id: str, process: BackgroundProcess
    ) -> bool:
        """Return whether *process* is still alive inside the workspace."""
        test = liveness_test(str(process.pid), shlex.quote(process.exit_path))
        exit_code, _ = await runtime.exec_command_wait(
            instance_id,
            command=["sh", "-lc", test],
            workdir="/workspace",
            max_output=PROBE_OUTPUT_LIMIT,
        )
        return exit_code == 0

    async def _read_background_exit_code(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        exit_path: str,
    ) -> int | None:
        """Read the exit code recorded in *exit_path*, if any."""
        exit_code, output = await runtime.exec_command_wait(
            instance_id,
            command=["cat", exit_path],
            workdir="/workspace",
            max_output=PROBE_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            return None
        try:
            return int(output.strip().split()[0])
        except (IndexError, ValueError):
            return None

    async def _kill_background_pid(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        pid: int,
        signal: str,
    ) -> None:
        """Best-effort signal delivery to a background process group."""
        script = (
            f"kill -{signal} -{int(pid)} 2>/dev/null || "
            f"kill -{signal} {int(pid)} 2>/dev/null || true"
        )
        await runtime.exec_command_wait(
            instance_id,
            command=["sh", "-lc", script],
            workdir="/workspace",
            max_output=PROBE_OUTPUT_LIMIT,
        )

    async def _background_start_lock(
        self, workspace_id: uuid.UUID, process_id: str
    ) -> asyncio.Lock:
        """Return the serialising lock for one workspace/process_id pair.

        Return the retained lock for this workspace/process pair.
        """
        return await self._background_start_lock_map.get((workspace_id, process_id))

    async def _await_background_exit(
        self, runtime: RuntimeBackend, instance_id: str, process: BackgroundProcess
    ) -> bool:
        """Poll until *process* is gone or the grace ends; return whether gone."""
        elapsed = 0.0
        while elapsed <= BACKGROUND_STOP_GRACE_S:
            if not await self._is_running(runtime, instance_id, process):
                return True
            await asyncio.sleep(BACKGROUND_STOP_POLL_S)
            elapsed += BACKGROUND_STOP_POLL_S
        return False

    async def _stop_background_pid_graceful(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        process: BackgroundProcess,
    ) -> None:
        """Best-effort stop of one background process (TERM -> grace -> KILL)."""
        pid = process.pid
        try:
            if not await self._is_running(runtime, instance_id, process):
                return
            await self._kill_background_pid(runtime, instance_id, pid, "TERM")
            if await self._await_background_exit(runtime, instance_id, process):
                return
            if await self._is_running(runtime, instance_id, process):
                await self._kill_background_pid(runtime, instance_id, pid, "KILL")
        except Exception:
            logger.exception(
                "background_process_restart_stop_failed",
                old_pid=pid,
            )

    async def drop_background_tracking(
        self, workspace_id: uuid.UUID, *, reason: str
    ) -> int:
        """Drop in-memory tracking after the VM was rebooted.

        RAM processes are dead by definition, so PID entries can never
        be valid again; keeping them would report stale ``exited`` rows
        and risk signalling a reused foreign PID.
        """
        async with self._background_lock:
            entries = self._background_processes.pop(workspace_id, None)
        count = len(entries) if entries else 0
        if count:
            logger.info(
                "background_processes_dropped_after_restart",
                workspace_id=str(workspace_id),
                count=count,
                reason=reason,
            )
        return count
