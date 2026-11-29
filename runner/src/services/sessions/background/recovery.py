"""Reattach background processes after restarts and stop them with workspaces."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import structlog

from ...capture_fence import live_interaction
from .guest import (
    _BACKGROUND_STOP_GRACE_S,
    _BACKGROUND_STOP_POLL_S,
    _BACKGROUND_VERIFY_MAX_ENTRIES,
    BackgroundGuest,
    BackgroundProcess,
    _status_dict,
)

logger = structlog.get_logger(__name__)


class BackgroundRecovery(BackgroundGuest):
    """Verify expected processes against the guest and end them in bulk."""

    @live_interaction
    async def verify_and_reattach_background_processes(
        self,
        workspace_id: uuid.UUID,
        expected: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Verify untracked ("vanished") processes and reattach live ones.

        The backend sends candidate ``{process_id, pid, log_path,
        exit_path, command?, workdir?, name?}`` dicts for DB-RUNNING rows
        that no longer appear in the runner report (typically after a
        runner restart wiped in-memory tracking). For each candidate:

        - already tracked -> normal live status (no state change);
        - untracked but PID alive -> reattach into
          ``_background_processes`` (idempotent) and report ``running``;
        - untracked and PID dead but exit file readable -> ``exited``
          with the recorded code (no tracking);
        - otherwise -> ``unknown`` (no tracking).

        A runtime/workspace failure yields a per-candidate error entry
        instead of failing the whole batch. Paths outside
        ``BACKGROUND_PROCESS_DIR`` (or with a failing process_id) are
        rejected fail-closed as ``unknown`` so a hostile payload can
        neither reattach nor probe arbitrary files.
        """
        results: list[dict[str, Any]] = []
        if not isinstance(expected, list):
            raise ValueError("expected must be a list")
        if len(expected) > _BACKGROUND_VERIFY_MAX_ENTRIES:
            raise ValueError(
                f"expected must hold at most {_BACKGROUND_VERIFY_MAX_ENTRIES} entries"
            )
        try:
            if self._get_cached is None or self._get_runtime is None:
                raise RuntimeError(
                    "BackgroundProcessManager has no workspace lookup configured"
                )
            info = self._get_cached(workspace_id)
            runtime = self._get_runtime(workspace_id)
            if not info.instance_id:
                raise RuntimeError("Workspace has no instance assigned")
        except Exception as exc:
            for candidate in expected:
                raw_id = (
                    candidate.get("process_id")
                    if isinstance(candidate, dict)
                    else None
                )
                results.append(
                    _status_dict(
                        str(raw_id or ""), "unknown", None, None, str(exc)
                    )
                )
            return results

        for candidate in expected:
            if not isinstance(candidate, dict):
                results.append(
                    _status_dict("", "unknown", None, None, "invalid candidate entry")
                )
                continue
            raw_process_id = candidate.get("process_id", "")
            try:
                cleaned_process_id = self._sanitize_process_id(
                    str(raw_process_id or "")
                )
            except ValueError as exc:
                results.append(
                    _status_dict(
                        str(raw_process_id or ""),
                        "unknown",
                        None,
                        None,
                        str(exc),
                    )
                )
                continue
            raw_pid = candidate.get("pid")
            try:
                pid = int(raw_pid)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                results.append(
                    _status_dict(
                        cleaned_process_id,
                        "unknown",
                        None,
                        None,
                        f"Invalid pid: {raw_pid!r}",
                    )
                )
                continue
            if pid <= 0:
                results.append(
                    _status_dict(
                        cleaned_process_id,
                        "unknown",
                        None,
                        pid,
                        f"Invalid pid: {raw_pid!r}",
                    )
                )
                continue
            try:
                log_path = self._sanitize_background_file_path(
                    candidate.get("log_path"), ".log"
                )
                exit_path = self._sanitize_background_file_path(
                    candidate.get("exit_path"), ".exit"
                )
                async with self._background_lock:
                    tracked = self._background_processes.get(
                        workspace_id, {}
                    ).get(cleaned_process_id)
                if tracked is not None:
                    status = await self._background_status_locked(
                        runtime, info.instance_id, tracked
                    )
                    results.append(status)
                    continue
                if await self._probe_background_pid(
                    runtime, info.instance_id, pid
                ):
                    command = candidate.get("command", "")
                    if not isinstance(command, str):
                        command = ""
                    workdir = candidate.get("workdir", "/workspace")
                    try:
                        safe_workdir = self._sanitize_exec_workdir(workdir)
                    except ValueError:
                        safe_workdir = "/workspace"
                    name = candidate.get("name", "")
                    if not isinstance(name, str):
                        name = ""
                    entry = BackgroundProcess(
                        process_id=cleaned_process_id,
                        workspace_id=workspace_id,
                        pid=pid,
                        command=command.strip() if command else "",
                        workdir=safe_workdir,
                        log_path=log_path,
                        exit_path=exit_path,
                        name=name,
                    )
                    async with self._background_lock:
                        existing = self._background_processes.get(
                            workspace_id, {}
                        ).get(cleaned_process_id)
                        if existing is None:
                            self._background_processes.setdefault(
                                workspace_id, {}
                            )[cleaned_process_id] = entry
                        else:
                            # A concurrent start won the slot while the
                            # probes were in flight: report the winner's
                            # live status instead of overwriting it.
                            winner = existing
                    if existing is not None:
                        status = await self._background_status_locked(
                            runtime, info.instance_id, winner
                        )
                        results.append(status)
                        continue
                    logger.info(
                        "background_process_reattached",
                        workspace_id=str(workspace_id),
                        process_id=cleaned_process_id,
                        pid=pid,
                    )
                    results.append(
                        _status_dict(cleaned_process_id, "running", None, pid)
                    )
                    continue
                exit_code = await self._read_background_exit_code(
                    runtime, info.instance_id, exit_path
                )
                if exit_code is None:
                    results.append(
                        _status_dict(cleaned_process_id, "unknown", None, pid)
                    )
                else:
                    results.append(
                        _status_dict(
                            cleaned_process_id, "exited", exit_code, pid
                        )
                    )
            except Exception as exc:
                logger.exception(
                    "background_process_verify_failed",
                    workspace_id=str(workspace_id),
                    process_id=cleaned_process_id,
                )
                results.append(
                    _status_dict(
                        cleaned_process_id, "unknown", None, pid, str(exc)
                    )
                )
        return results

    async def _kill_all_background_processes(
        self,
        workspace_id: uuid.UUID,
        *,
        reason: str,
    ) -> None:
        """Best-effort kill of every tracked process for a workspace.

        Mirrors the single-stop protocol per PID: SIGTERM, a grace poll,
        then SIGKILL for survivors, followed by one verification probe.
        Tracking is dropped only after the kill attempt ran; when the
        workspace/runtime is gone there is nothing left to signal, so
        tracking is dropped as well (only a runtime stop/remove can
        guarantee death in that case — both callers do exactly that).
        """
        async with self._background_lock:
            entries = list(self._background_processes.get(workspace_id, {}).values())
        if not entries:
            return
        kill_attempted = False
        try:
            info = (
                self._get_cached(workspace_id)
                if self._get_cached is not None
                else None
            )
        except ValueError:
            # Registry cache miss (``WorkspaceRegistry.get_cached``
            # raises ``ValueError("... not found")`` for absent ids,
            # e.g. evicted by ``sync_from_runtime`` or a double
            # remove). Nothing left to signal — fall through to the
            # kill-skipped path below. Narrow on purpose: unexpected
            # errors must propagate, not be silently swallowed.
            info = None
        runtime = None
        if info is not None and self._get_runtime is not None:
            try:
                runtime = self._get_runtime(workspace_id)
            except (ValueError, RuntimeError):
                # Expected resolution failures: cache miss in the
                # ``get_cached``-inside-``get_runtime`` race, or a
                # missing runtime type. Both mean nothing left to
                # signal — fall through to kill-skipped. Narrow on
                # purpose: unexpected errors must propagate.
                runtime = None
        # When the workspace is unknown, its runtime is missing, or it
        # has no instance, there is nothing left to signal; drop tracking
        # after logging the skip.
        if info is None or runtime is None or not info.instance_id:
            logger.warning(
                "background_processes_kill_skipped",
                workspace_id=str(workspace_id),
                reason=reason,
            )
        else:
            kill_attempted = True
            for entry in entries:
                try:
                    if await self._probe_background_pid(
                        runtime, info.instance_id, entry.pid
                    ):
                        await self._kill_background_pid(
                            runtime, info.instance_id, entry.pid, "TERM"
                        )
                except Exception:
                    logger.exception(
                        "background_process_kill_failed",
                        workspace_id=str(workspace_id),
                        process_id=entry.process_id,
                        reason=reason,
                    )
            # Grace between TERM and KILL (the single-stop protocol).
            elapsed = 0.0
            while elapsed <= _BACKGROUND_STOP_GRACE_S:
                try:
                    alive = [
                        entry
                        for entry in entries
                        if await self._probe_background_pid(
                            runtime, info.instance_id, entry.pid
                        )
                    ]
                except Exception:
                    logger.exception(
                        "background_process_kill_failed",
                        workspace_id=str(workspace_id),
                        reason=reason,
                    )
                    alive = list(entries)
                if not alive:
                    break
                await asyncio.sleep(_BACKGROUND_STOP_POLL_S)
                elapsed += _BACKGROUND_STOP_POLL_S
            for entry in entries:
                try:
                    if await self._probe_background_pid(
                        runtime, info.instance_id, entry.pid
                    ):
                        await self._kill_background_pid(
                            runtime, info.instance_id, entry.pid, "KILL"
                        )
                except Exception:
                    logger.exception(
                        "background_process_kill_failed",
                        workspace_id=str(workspace_id),
                        process_id=entry.process_id,
                        reason=reason,
                    )
            # Final verification: log survivors instead of silently
            # dropping them — a setsid grandchild with its own session
            # can escape even the group kill.
            for entry in entries:
                try:
                    if await self._probe_background_pid(
                        runtime, info.instance_id, entry.pid
                    ):
                        logger.warning(
                            "background_process_survived_kill_all",
                            workspace_id=str(workspace_id),
                            process_id=entry.process_id,
                            pid=entry.pid,
                            reason=reason,
                        )
                except Exception:
                    logger.exception(
                        "background_process_kill_failed",
                        workspace_id=str(workspace_id),
                        process_id=entry.process_id,
                        reason=reason,
                    )
        async with self._background_lock:
            self._background_processes.pop(workspace_id, None)
        logger.info(
            "background_processes_killed",
            workspace_id=str(workspace_id),
            count=len(entries),
            reason=reason,
            kill_attempted=kill_attempted,
        )
