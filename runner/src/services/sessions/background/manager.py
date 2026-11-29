"""Background process RPC: start, status, list and stop."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import structlog

from ....runtime.base import PROBE_OUTPUT_LIMIT, RuntimeBackend
from ....runtime.stream_wrapper import validated_env
from ...capture_fence import live_interaction
from .guest import (
    _BACKGROUND_STATUS_BATCH_SIZE,
    _BACKGROUND_STOP_GRACE_S,
    _BACKGROUND_STOP_POLL_S,
    BackgroundProcess,
    _status_dict,
)
from .recovery import BackgroundRecovery

logger = structlog.get_logger(__name__)


class BackgroundProcessManager(BackgroundRecovery):
    """Own detached workspace processes for the harness."""

    @live_interaction
    async def start_background_process(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
        command: str,
        workdir: str = "/workspace",
        env: dict[str, str] | None = None,
        name: str = "",
        *,
        log_path: str,
        exit_path: str,
    ) -> dict[str, Any]:
        """Start a detached background process inside a workspace.

        Args:
            workspace_id: Target workspace.
            process_id: Backend-assigned unique id (used for log/exit files).
            command: Shell command to run detached (non-empty).
            workdir: Working directory inside the workspace VM/container.
            env: Optional per-process environment overrides.
            name: Optional human-readable process name.
            log_path: Backend-assigned log path inside the process directory.
            exit_path: Backend-assigned exit-code path inside the same directory.

        Returns:
            Dict with ``process_id``, ``pid``, ``log_path``, ``exit_path``.
        """
        cleaned_process_id = self._sanitize_process_id(process_id)
        log_path = self._sanitize_background_file_path(log_path, ".log")
        exit_path = self._sanitize_background_file_path(exit_path, ".exit")
        if not (command or "").strip():
            raise ValueError("command must not be empty")
        safe_workdir = self._sanitize_exec_workdir(workdir)
        if self._get_cached is None or self._get_runtime is None:
            raise RuntimeError(
                "BackgroundProcessManager has no workspace lookup configured"
            )
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")

        extra_env = validated_env(env)

        # Restart safety: serialised per process_id so two concurrent
        # starts cannot orphan each other's PID (the tracking dict would
        # otherwise keep only the last writer and leak the loser's
        # process). A living old PID is best-effort stopped (TERM ->
        # grace -> KILL) before the new run starts; the tracking entry
        # itself is replaced below after start.
        start_lock = await self._background_start_lock(
            workspace_id, cleaned_process_id
        )
        async with start_lock:
            if self.capture_fence is not None:
                self.capture_fence.check_current(workspace_id)
            async with self._background_lock:
                old_entry = self._background_processes.get(
                    workspace_id, {}
                ).get(cleaned_process_id)
            old_pid = old_entry.pid if old_entry is not None else None
            if old_pid is not None:
                await self._stop_background_pid_graceful(
                    runtime, info.instance_id, old_pid
                )
            start_shell = self._build_background_start_shell(
                command.strip(),
                log_path,
                exit_path,
                extra_env,
                self._credential_env_file,
            )
            exit_code, output = await runtime.exec_command_wait(
                info.instance_id,
                command=["sh", "-lc", start_shell],
                workdir=safe_workdir,
                max_output=PROBE_OUTPUT_LIMIT,
            )
            if exit_code != 0:
                raise RuntimeError(f"Failed to start background process: {output}")
            try:
                pid = int(output.strip().split()[-1])
            except (IndexError, ValueError) as exc:
                raise RuntimeError(
                    f"Failed to parse background process pid: {output!r}"
                ) from exc

            entry = BackgroundProcess(
                process_id=cleaned_process_id,
                workspace_id=workspace_id,
                pid=pid,
                command=command.strip(),
                workdir=safe_workdir,
                log_path=log_path,
                exit_path=exit_path,
                name=name or "",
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

    async def _background_status_locked(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        entry: BackgroundProcess,
        *,
        is_running: bool | None = None,
    ) -> dict[str, Any]:
        """Resolve status, optionally reusing a batched liveness observation."""
        if is_running is None:
            is_running = await self._probe_background_pid(
                runtime, instance_id, entry.pid
            )
        if is_running:
            return _status_dict(entry.process_id, "running", None, entry.pid)
        exit_code = await self._read_background_exit_code(
            runtime, instance_id, entry.exit_path
        )
        if exit_code is None:
            return _status_dict(entry.process_id, "unknown", None, entry.pid)
        return _status_dict(entry.process_id, "exited", exit_code, entry.pid)

    async def _background_statuses(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        entries: list[BackgroundProcess],
        *,
        tolerate_errors: bool = False,
    ) -> list[dict[str, Any]]:
        """Probe tracked PIDs in bounded batches, preserving entry order.

        Only stopped processes need the existing exit-file read. Heartbeats
        tolerate failures per batch/read; interactive callers propagate them.
        Cancellation always propagates, and no tracking state is changed.
        """
        results: list[dict[str, Any]] = []
        for offset in range(0, len(entries), _BACKGROUND_STATUS_BATCH_SIZE):
            batch = entries[offset : offset + _BACKGROUND_STATUS_BATCH_SIZE]
            try:
                if len(batch) == 1:
                    running = [
                        await self._probe_background_pid(
                            runtime, instance_id, batch[0].pid
                        )
                    ]
                else:
                    code, output = await runtime.exec_command_wait(
                        instance_id,
                        command=[
                            "sh",
                            "-c",
                            (
                                'for pid do if kill -0 "$pid" 2>/dev/null; then '
                                "printf '1\\n'; else printf '0\\n'; fi; done"
                            ),
                            "background-status",
                            *(str(int(entry.pid)) for entry in batch),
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
                    running = [row == "1" for row in rows]
            except Exception:
                if not tolerate_errors:
                    raise
                logger.exception(
                    "background_heartbeat_failed",
                    workspace_id=str(batch[0].workspace_id),
                )
                results.extend(
                    _status_dict(entry.process_id, "unknown", None, entry.pid)
                    for entry in batch
                )
                continue

            for entry, is_running in zip(batch, running, strict=True):
                try:
                    results.append(
                        await self._background_status_locked(
                            runtime, instance_id, entry, is_running=is_running
                        )
                    )
                except Exception:
                    if not tolerate_errors:
                        raise
                    logger.exception(
                        "background_heartbeat_failed",
                        workspace_id=str(entry.workspace_id),
                        process_id=entry.process_id,
                    )
                    results.append(
                        _status_dict(entry.process_id, "unknown", None, entry.pid)
                    )
        return results

    def _get_background_entry(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
    ) -> BackgroundProcess:
        """Return the tracked entry or raise for unknown process ids."""
        cleaned = self._sanitize_process_id(process_id)
        entry = self._background_processes.get(workspace_id, {}).get(cleaned)
        if entry is None:
            raise ValueError(
                f"Background process {cleaned} not found "
                f"for workspace {workspace_id}"
            )
        return entry

    @live_interaction
    async def get_background_status(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
    ) -> dict[str, Any]:
        """Return the live status of one tracked background process."""
        if self._get_cached is None or self._get_runtime is None:
            raise RuntimeError(
                "BackgroundProcessManager has no workspace lookup configured"
            )
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        async with self._background_lock:
            entry = self._get_background_entry(workspace_id, process_id)
        return await self._background_status_locked(runtime, info.instance_id, entry)

    @live_interaction
    async def list_background_processes(
        self,
        workspace_id: uuid.UUID,
    ) -> list[dict[str, Any]]:
        """Return live statuses for all tracked background processes."""
        if self._get_cached is None or self._get_runtime is None:
            raise RuntimeError(
                "BackgroundProcessManager has no workspace lookup configured"
            )
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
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

    @live_interaction
    async def stop_background_process(
        self,
        workspace_id: uuid.UUID,
        process_id: str,
    ) -> dict[str, Any]:
        """Stop a tracked background process and drop it from tracking.

        Sends SIGTERM, waits up to a short grace period, then escalates to
        SIGKILL. Already exited processes are cleaned up and reported as
        exited.
        """
        if self._get_cached is None or self._get_runtime is None:
            raise RuntimeError(
                "BackgroundProcessManager has no workspace lookup configured"
            )
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        async with self._background_lock:
            entry = self._get_background_entry(workspace_id, process_id)

        if not await self._probe_background_pid(runtime, info.instance_id, entry.pid):
            exit_code = await self._read_background_exit_code(
                runtime, info.instance_id, entry.exit_path
            )
            async with self._background_lock:
                self._background_processes.get(workspace_id, {}).pop(
                    entry.process_id, None
                )
            logger.info(
                "background_process_already_exited",
                workspace_id=str(workspace_id),
                process_id=entry.process_id,
                exit_code=exit_code,
            )
            return {
                "process_id": entry.process_id,
                "stopped": False,
                "status": "exited" if exit_code is not None else "unknown",
                "exit_code": exit_code,
                "pid": entry.pid,
            }

        await self._kill_background_pid(runtime, info.instance_id, entry.pid, "TERM")
        elapsed = 0.0
        stopped = False
        while elapsed <= _BACKGROUND_STOP_GRACE_S:
            if not await self._probe_background_pid(
                runtime, info.instance_id, entry.pid
            ):
                stopped = True
                break
            await asyncio.sleep(_BACKGROUND_STOP_POLL_S)
            elapsed += _BACKGROUND_STOP_POLL_S
        if not stopped:
            await self._kill_background_pid(
                runtime, info.instance_id, entry.pid, "KILL"
            )
            # Same grace poll as after TERM: the wrapper's exit file is
            # only written once the shell actually dies, so wait for the
            # PID to disappear before reading it (avoids "unknown" with
            # a lost exit code on fast kills).
            elapsed = 0.0
            while elapsed <= _BACKGROUND_STOP_GRACE_S:
                if not await self._probe_background_pid(
                    runtime, info.instance_id, entry.pid
                ):
                    break
                await asyncio.sleep(_BACKGROUND_STOP_POLL_S)
                elapsed += _BACKGROUND_STOP_POLL_S
            stopped = True
        exit_code = await self._read_background_exit_code(
            runtime, info.instance_id, entry.exit_path
        )
        async with self._background_lock:
            self._background_processes.get(workspace_id, {}).pop(
                entry.process_id, None
            )
        logger.info(
            "background_process_stopped",
            workspace_id=str(workspace_id),
            process_id=entry.process_id,
            pid=entry.pid,
        )
        return {
            "process_id": entry.process_id,
            "stopped": stopped,
            "status": "exited" if exit_code is not None else "unknown",
            "exit_code": exit_code,
            "pid": entry.pid,
        }
