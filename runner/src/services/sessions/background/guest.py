"""Guest-side primitives of background processes: paths, start shell, signals."""

from __future__ import annotations

import asyncio
import re
import shlex
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TypeAlias

import structlog

from src.generated import realtime_runner as protocol
from src.models import WorkspaceInfo
from src.runtime.base import PROBE_OUTPUT_LIMIT, RuntimeBackend
from src.runtime.json_values import JsonObject
from src.runtime.stream_wrapper import validated_env
from src.services.capture_fence import CaptureFence
from src.services.credentials import WORKSPACE_CREDENTIAL_ENV_FILE
from src.services.workspace_helpers import KeyedLockMap
from src.services.workspace_helpers import (
    sanitize_exec_workdir as _canonical_sanitize_exec_workdir,
)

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
    env: dict[str, str] | None = None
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


class BackgroundGuest:
    """Track background processes and drive them inside the guest."""

    def __init__(
        self,
        runtime: RuntimeBackend | None = None,
        get_cached: Callable[[uuid.UUID], WorkspaceInfo] | None = None,
        get_runtime: Callable[[uuid.UUID], RuntimeBackend] | None = None,
        sanitize_exec_workdir: Callable[[str], str] | None = None,
        credential_env_file: str = WORKSPACE_CREDENTIAL_ENV_FILE,
    ) -> None:
        self.capture_fence: CaptureFence | None = None
        self._runtime = runtime
        self._get_cached = get_cached
        self._get_runtime = get_runtime
        self._sanitize_exec_workdir = (
            sanitize_exec_workdir
            if sanitize_exec_workdir is not None
            else _canonical_sanitize_exec_workdir
        )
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

    def _target(self, workspace_id: uuid.UUID) -> tuple[WorkspaceInfo, RuntimeBackend]:
        """Return the running workspace and its runtime, or raise."""
        if self._get_cached is None or self._get_runtime is None:
            raise RuntimeError(
                "BackgroundProcessManager has no workspace lookup configured"
            )
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        return info, runtime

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

        ``credential_env_file`` defaults to the runner guest path; manager
        calls pass the configured ``self._credential_env_file``.
        """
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
            f"rm -f {shlex.quote(exit_path)} && "
            f"setsid bash -c {shlex.quote(runner_cmd + '; echo $? > ' + exit_path)}"
            f" > {shlex.quote(log_path)} 2>&1 < /dev/null & echo $!"
        )

    async def _probe_background_pid(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        pid: int,
    ) -> bool:
        """Return True when *pid* is still alive inside the workspace."""
        exit_code, _ = await runtime.exec_command_wait(
            instance_id,
            command=["sh", "-lc", f"kill -0 {int(pid)} 2>/dev/null"],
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
        self, runtime: RuntimeBackend, instance_id: str, pid: int
    ) -> bool:
        """Poll until *pid* is gone or the stop grace ends; return whether gone."""
        elapsed = 0.0
        while elapsed <= BACKGROUND_STOP_GRACE_S:
            if not await self._probe_background_pid(runtime, instance_id, pid):
                return True
            await asyncio.sleep(BACKGROUND_STOP_POLL_S)
            elapsed += BACKGROUND_STOP_POLL_S
        return False

    async def _stop_background_pid_graceful(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        pid: int,
    ) -> None:
        """Best-effort stop of one background PID (TERM -> grace -> KILL)."""
        try:
            if not await self._probe_background_pid(runtime, instance_id, pid):
                return
            await self._kill_background_pid(runtime, instance_id, pid, "TERM")
            if await self._await_background_exit(runtime, instance_id, pid):
                return
            if await self._probe_background_pid(runtime, instance_id, pid):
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
