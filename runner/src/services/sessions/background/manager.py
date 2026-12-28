"""Background process RPC: start, status, list and stop."""

from __future__ import annotations

import asyncio
import uuid

import structlog

from src.models import WorkspaceInfo
from src.runtime.base import OBSERVATION_TIMEOUT, PROBE_OUTPUT_LIMIT, RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.stream_wrapper import validated_env
from src.services.workspace_helpers import sanitize_exec_workdir

from .guest import (
    BACKGROUND_STATUS_BATCH_SIZE,
    BackgroundLaunch,
    BackgroundProcess,
    ProcessStatus,
    liveness_test,
    status_dict,
)
from .recovery import BackgroundRecovery

logger = structlog.get_logger(__name__)


#: Prints 1 or 0 for each pair of a PID and an exit file.
_BATCH_LIVENESS = (
    "while [ $# -gt 1 ]; do if "
    + liveness_test('"$1"', '"$2"')
    + "; then printf '1\\n'; else printf '0\\n'; fi; shift 2; done"
)


class BackgroundProcessManager(BackgroundRecovery):
    """Own detached workspace processes for the harness."""

    @live_interaction
    async def start_background_process(
        self, workspace_id: uuid.UUID, launch: BackgroundLaunch
    ) -> ProcessStatus:
        """Start a detached background process inside a workspace.

        ``launch.process_id`` is the backend-assigned unique id; the command
        must be non-empty; ``log_path``/``exit_path`` are backend-assigned
        files inside the process directory, new ones for every run. So a start
        that is repeated after a restart of the runner finds what runs already.

        Returns:
            Dict with ``process_id``, ``pid``, ``log_path``, ``exit_path``.
        """
        cleaned_process_id = self.sanitize_process_id(launch.process_id)
        log_path = self._sanitize_background_file_path(launch.log_path, ".log")
        exit_path = self._sanitize_background_file_path(launch.exit_path, ".exit")
        command = (launch.command or "").strip()
        if not command:
            raise ValueError("command must not be empty")
        safe_workdir = sanitize_exec_workdir(launch.workdir)
        info, runtime = self._targets.running(workspace_id)
        extra_env = validated_env(launch.env)

        # Restart safety: serialised per process_id so two concurrent
        # starts cannot orphan each other's PID (the tracking dict would
        # otherwise keep only the last writer and leak the loser's
        # process). A living old PID is best-effort stopped (TERM ->
        # grace -> KILL) before the new run starts; the tracking entry
        # itself is replaced below after start.
        start_lock = await self._background_start_lock(workspace_id, cleaned_process_id)
        async with start_lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            async with self._background_lock:
                old_entry = self._background_processes.get(workspace_id, {}).get(
                    cleaned_process_id
                )
            if old_entry is not None and old_entry.exit_path != exit_path:
                await self._stop_background_pid_graceful(
                    runtime, info.instance_id, old_entry
                )
            start_shell = self._build_background_start_shell(
                command, log_path, exit_path, extra_env, self._credential_env_file
            )
            pid = await self._start_detached(info, runtime, start_shell, safe_workdir)
            entry = BackgroundProcess(
                process_id=cleaned_process_id,
                workspace_id=workspace_id,
                pid=pid,
                command=command,
                workdir=safe_workdir,
                log_path=log_path,
                exit_path=exit_path,
                name=launch.name or "",
            )
            async with self._background_lock:
                self._background_processes.setdefault(workspace_id, {})[
                    cleaned_process_id
                ] = entry
        logger.info(
            "background_process_started",
            workspace_id=str(workspace_id),
            process_id=cleaned_process_id,
            pid=pid,
        )
        return {
            "process_id": cleaned_process_id,
            "pid": pid,
            "log_path": log_path,
            "exit_path": exit_path,
        }

    @staticmethod
    async def _start_detached(
        info: WorkspaceInfo, runtime: RuntimeBackend, start_shell: str, workdir: str
    ) -> int:
        """Run the detached start shell and return the process id it echoes."""
        exit_code, output = await runtime.exec_command_wait(
            info.instance_id,
            command=["sh", "-lc", start_shell],
            workdir=workdir,
            max_output=PROBE_OUTPUT_LIMIT,
        )
        if exit_code != 0:
            raise RuntimeError(f"Failed to start background process: {output}")
        try:
            return int(output.strip().split()[-1])
        except (IndexError, ValueError) as exc:
            raise RuntimeError(
                f"Failed to parse background process pid: {output!r}"
            ) from exc

    async def _batch_liveness(
        self, runtime: RuntimeBackend, instance_id: str, batch: list[BackgroundProcess]
    ) -> list[bool]:
        """Probe the liveness of one batch of processes in one guest exec."""
        if len(batch) == 1:
            return [await self._is_running(runtime, instance_id, batch[0])]
        code, output = await runtime.exec_command_wait(
            instance_id,
            command=[
                "sh",
                "-c",
                _BATCH_LIVENESS,
                "background-status",
                *(word for each in batch for word in (str(each.pid), each.exit_path)),
            ],
            workdir="/workspace",
            max_output=PROBE_OUTPUT_LIMIT,
        )
        rows = output.splitlines()
        if (
            code != 0
            or len(rows) != len(batch)
            or any(row not in {"0", "1"} for row in rows)
        ):
            raise RuntimeError("Invalid background liveness response")
        return [row == "1" for row in rows]

    async def _tolerant_status(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        entry: BackgroundProcess,
        *,
        is_running: bool,
    ) -> ProcessStatus:
        """Resolve one heartbeat status; a failed read reports ``unknown``."""
        try:
            return await self._background_status_locked(
                runtime, instance_id, entry, is_running=is_running
            )
        except Exception:
            logger.exception(
                "background_heartbeat_failed",
                workspace_id=str(entry.workspace_id),
                process_id=entry.process_id,
            )
            return status_dict(entry.process_id, "unknown", None, entry.pid)

    async def _batch_statuses(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        batch: list[BackgroundProcess],
        *,
        tolerate_errors: bool,
    ) -> list[ProcessStatus]:
        """Resolve the statuses of one batch (heartbeats tolerate failures)."""
        try:
            running = await self._batch_liveness(runtime, instance_id, batch)
        except Exception:
            if not tolerate_errors:
                raise
            logger.exception(
                "background_heartbeat_failed",
                workspace_id=str(batch[0].workspace_id),
            )
            return [
                status_dict(entry.process_id, "unknown", None, entry.pid)
                for entry in batch
            ]
        results: list[ProcessStatus] = []
        for entry, is_running in zip(batch, running, strict=True):
            if tolerate_errors:
                status = await self._tolerant_status(
                    runtime, instance_id, entry, is_running=is_running
                )
            else:
                status = await self._background_status_locked(
                    runtime, instance_id, entry, is_running=is_running
                )
            results.append(status)
        return results

    async def _background_statuses(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        entries: list[BackgroundProcess],
        *,
        tolerate_errors: bool = False,
    ) -> list[ProcessStatus]:
        """Probe tracked PIDs in bounded batches, preserving entry order.

        Only stopped processes need the existing exit-file read. Heartbeats
        tolerate failures per batch/read; interactive callers propagate them.
        Cancellation always propagates, and no tracking state is changed.
        """
        results: list[ProcessStatus] = []
        for offset in range(0, len(entries), BACKGROUND_STATUS_BATCH_SIZE):
            batch = entries[offset : offset + BACKGROUND_STATUS_BATCH_SIZE]
            results.extend(
                await self._batch_statuses(
                    runtime, instance_id, batch, tolerate_errors=tolerate_errors
                )
            )
        return results

    async def heartbeat_processes(self, info: WorkspaceInfo) -> list[ProcessStatus]:
        """Report the tracked processes of a running workspace for a heartbeat.

        A failed probe reports each tracked process as ``unknown`` instead of
        dropping it, so the backend keeps its rows.
        """
        async with self._background_lock:
            tracked = list(
                self._background_processes.get(info.workspace_id, {}).values()
            )
        if not tracked:
            return []
        try:
            if not info.instance_id:
                raise RuntimeError("runtime unavailable")
            runtime = self._targets.get_runtime(info.workspace_id)
            return await asyncio.wait_for(
                self._background_statuses(
                    runtime, info.instance_id, tracked, tolerate_errors=True
                ),
                OBSERVATION_TIMEOUT,
            )
        except Exception:
            logger.exception(
                "background_heartbeat_failed", workspace_id=str(info.workspace_id)
            )
            return [
                status_dict(entry.process_id, "unknown", None, entry.pid)
                for entry in tracked
            ]

    def _get_background_entry(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
    ) -> BackgroundProcess:
        """Return the tracked entry or raise for unknown process ids."""
        cleaned = self.sanitize_process_id(process_id)
        entry = self._background_processes.get(workspace_id, {}).get(cleaned)
        if entry is None:
            raise ValueError(
                f"Background process {cleaned} not found for workspace {workspace_id}"
            )
        return entry

    @live_interaction
    async def get_background_status(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
    ) -> ProcessStatus:
        """Return the live status of one tracked background process."""
        info, runtime = self._targets.running(workspace_id)
        async with self._background_lock:
            entry = self._get_background_entry(workspace_id, process_id)
        return await self._background_status_locked(runtime, info.instance_id, entry)

    @live_interaction
    async def list_background_processes(
        self,
        workspace_id: uuid.UUID,
    ) -> list[ProcessStatus]:
        """Return live statuses for all tracked background processes."""
        info, runtime = self._targets.running(workspace_id)
        async with self._background_lock:
            entries = list(self._background_processes.get(workspace_id, {}).values())
        statuses = await self._background_statuses(runtime, info.instance_id, entries)
        return [
            {
                **status,
                "command": entry.command,
                "workdir": entry.workdir,
                "log_path": entry.log_path,
                "name": entry.name,
                "started_at": entry.started_at.isoformat(),
            }
            for entry, status in zip(entries, statuses, strict=True)
        ]

    async def _untrack(self, entry: BackgroundProcess) -> None:
        """Drop one entry from tracking."""
        async with self._background_lock:
            self._background_processes.get(entry.workspace_id, {}).pop(
                entry.process_id, None
            )

    @live_interaction
    async def stop_background_process(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
    ) -> ProcessStatus:
        """Stop a tracked background process and drop it from tracking.

        Sends SIGTERM, waits up to a short grace period, then escalates to
        SIGKILL. Already exited processes are cleaned up and reported as
        exited.
        """
        info, runtime = self._targets.running(workspace_id)
        async with self._background_lock:
            entry = self._get_background_entry(workspace_id, process_id)
        instance_id = info.instance_id
        stopped = False
        if await self._is_running(runtime, instance_id, entry):
            await self._kill_background_pid(runtime, instance_id, entry.pid, "TERM")
            if not await self._await_background_exit(runtime, instance_id, entry):
                await self._kill_background_pid(runtime, instance_id, entry.pid, "KILL")
                # Same grace poll as after TERM: the wrapper's exit file is
                # only written once the shell actually dies, so wait for the
                # PID to disappear before reading it (avoids "unknown" with
                # a lost exit code on fast kills).
                await self._await_background_exit(runtime, instance_id, entry)
            stopped = True
        exit_code = await self._read_background_exit_code(
            runtime, instance_id, entry.exit_path
        )
        await self._untrack(entry)
        logger.info(
            "background_process_stopped"
            if stopped
            else "background_process_already_exited",
            workspace_id=str(workspace_id),
            process_id=entry.process_id,
            pid=entry.pid,
            exit_code=exit_code,
        )
        return {
            "process_id": entry.process_id,
            "stopped": stopped,
            "status": "exited" if exit_code is not None else "unknown",
            "exit_code": exit_code,
            "pid": entry.pid,
        }
