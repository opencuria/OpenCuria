"""Reattach background processes after restarts and stop them with workspaces."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable
from dataclasses import dataclass

import structlog

from src.runtime.base import RuntimeBackend
from src.runtime.fencing import live_interaction
from src.runtime.json_values import is_json_object
from src.services.workspace_helpers import sanitize_exec_workdir

from .guest import (
    BACKGROUND_STOP_GRACE_S,
    BACKGROUND_STOP_POLL_S,
    BACKGROUND_VERIFY_MAX_ENTRIES,
    BackgroundGuest,
    BackgroundProcess,
    ProcessStatus,
    status_dict,
)

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class _Candidate:
    """A validated reattach candidate: id, PID and its process files."""

    process_id: str
    pid: int
    raw: dict[str, object]

    def text(self, key: str, default: str) -> str:
        """Return an optional text field; other types fall back to *default*."""
        value = self.raw.get(key, default)
        return value if isinstance(value, str) else default


def _json_int(value: object) -> int:
    """Convert a decoded JSON number or numeric text to an int.

    JSON ``true``/``false`` are no numbers, and an infinite number is refused
    like any other value that names no integer.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise TypeError(f"Not a number: {value!r}")
    try:
        return int(value)
    except OverflowError as exc:
        raise ValueError(f"Not a finite number: {value!r}") from exc


def _candidate(raw: object) -> _Candidate | ProcessStatus:
    """Validate one candidate's id and PID, or report why it is unusable."""
    if not is_json_object(raw):
        return status_dict("", "unknown", None, None, "invalid candidate entry")
    raw_process_id = raw.get("process_id", "")
    try:
        process_id = BackgroundGuest.sanitize_process_id(str(raw_process_id or ""))
    except ValueError as exc:
        return status_dict(str(raw_process_id or ""), "unknown", None, None, str(exc))
    raw_pid: object = raw.get("pid")
    try:
        pid = _json_int(raw_pid)
    except (TypeError, ValueError):
        return status_dict(
            process_id, "unknown", None, None, f"Invalid pid: {raw_pid!r}"
        )
    if pid <= 0:
        return status_dict(
            process_id, "unknown", None, pid, f"Invalid pid: {raw_pid!r}"
        )
    return _Candidate(process_id, pid, raw)


def _unreachable(expected: list[object], error: Exception) -> list[ProcessStatus]:
    """Report every candidate as unknown when the workspace cannot be reached."""
    return [
        status_dict(
            str((raw.get("process_id") if is_json_object(raw) else None) or ""),
            "unknown",
            None,
            None,
            str(error),
        )
        for raw in expected
    ]


class BackgroundRecovery(BackgroundGuest):
    """Verify expected processes against the guest and end them in bulk."""

    @live_interaction
    async def verify_and_reattach_background_processes(
        self,
        workspace_id: uuid.UUID,
        expected: list[object],
    ) -> list[ProcessStatus]:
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
        if len(expected) > BACKGROUND_VERIFY_MAX_ENTRIES:
            raise ValueError(
                f"expected must hold at most {BACKGROUND_VERIFY_MAX_ENTRIES} entries"
            )
        try:
            info, runtime = self._targets.running(workspace_id)
        except (ValueError, RuntimeError) as exc:
            return _unreachable(expected, exc)
        results: list[ProcessStatus] = []
        for raw in expected:
            candidate = _candidate(raw)
            if not isinstance(candidate, _Candidate):
                results.append(candidate)
                continue
            results.append(
                await self._verify_candidate(
                    workspace_id, runtime, info.instance_id, candidate
                )
            )
        return results

    async def _verify_candidate(
        self,
        workspace_id: uuid.UUID,
        runtime: RuntimeBackend,
        instance_id: str,
        candidate: _Candidate,
    ) -> ProcessStatus:
        """Report one candidate's status, reattaching it while it lives.

        Any failure of this candidate (paths, guest probes) becomes its own
        ``unknown`` entry with the error, so the rest of the batch is still
        verified.
        """
        process_id, pid = candidate.process_id, candidate.pid
        try:
            log_path = self._sanitize_background_file_path(
                candidate.raw.get("log_path"), ".log"
            )
            exit_path = self._sanitize_background_file_path(
                candidate.raw.get("exit_path"), ".exit"
            )
            async with self._background_lock:
                tracked = self._background_processes.get(workspace_id, {}).get(
                    process_id
                )
            if tracked is not None:
                return await self._background_status_locked(
                    runtime, instance_id, tracked
                )
            if await self._probe_background_pid(runtime, instance_id, pid):
                entry = self._reattach_entry(
                    workspace_id, candidate, log_path, exit_path
                )
                return await self._reattach(runtime, instance_id, entry)
            exit_code = await self._read_background_exit_code(
                runtime, instance_id, exit_path
            )
        except Exception as exc:
            logger.exception(
                "background_process_verify_failed",
                workspace_id=str(workspace_id),
                process_id=process_id,
            )
            return status_dict(process_id, "unknown", None, pid, str(exc))
        if exit_code is None:
            return status_dict(process_id, "unknown", None, pid)
        return status_dict(process_id, "exited", exit_code, pid)

    def _reattach_entry(
        self,
        workspace_id: uuid.UUID,
        candidate: _Candidate,
        log_path: str,
        exit_path: str,
    ) -> BackgroundProcess:
        """Build the tracking entry of a live candidate."""
        workdir = candidate.raw.get("workdir", "/workspace")
        if not isinstance(workdir, str):
            if workdir:
                raise TypeError("workdir must be text")
            workdir = ""
        try:
            safe_workdir = sanitize_exec_workdir(workdir)
        except ValueError:
            safe_workdir = "/workspace"
        return BackgroundProcess(
            process_id=candidate.process_id,
            workspace_id=workspace_id,
            pid=candidate.pid,
            command=candidate.text("command", "").strip(),
            workdir=safe_workdir,
            log_path=log_path,
            exit_path=exit_path,
            name=candidate.text("name", ""),
        )

    async def _reattach(
        self, runtime: RuntimeBackend, instance_id: str, entry: BackgroundProcess
    ) -> ProcessStatus:
        """Track a live untracked process; a concurrent start keeps its slot."""
        async with self._background_lock:
            slots = self._background_processes.setdefault(entry.workspace_id, {})
            winner = slots.setdefault(entry.process_id, entry)
        if winner is not entry:
            # A concurrent start won the slot while the probes were in
            # flight: report the winner's live status instead of overwriting.
            return await self._background_status_locked(runtime, instance_id, winner)
        logger.info(
            "background_process_reattached",
            workspace_id=str(entry.workspace_id),
            process_id=entry.process_id,
            pid=entry.pid,
        )
        return status_dict(entry.process_id, "running", None, entry.pid)

    async def _background_status_locked(
        self,
        runtime: RuntimeBackend,
        instance_id: str,
        entry: BackgroundProcess,
        *,
        is_running: bool | None = None,
    ) -> ProcessStatus:
        """Resolve status, optionally reusing a batched liveness observation."""
        if is_running is None:
            is_running = await self._probe_background_pid(
                runtime, instance_id, entry.pid
            )
        if is_running:
            return status_dict(entry.process_id, "running", None, entry.pid)
        exit_code = await self._read_background_exit_code(
            runtime, instance_id, entry.exit_path
        )
        if exit_code is None:
            return status_dict(entry.process_id, "unknown", None, entry.pid)
        return status_dict(entry.process_id, "exited", exit_code, entry.pid)

    def _kill_target(self, workspace_id: uuid.UUID) -> _KillTarget | None:
        """Return the instance and runtime to signal, ``None`` if nothing is left.

        A registry cache miss (``get_cached`` raises ``ValueError`` for absent
        ids, e.g. evicted by ``sync_from_runtime`` or a double remove) or a
        missing runtime means nothing is left to signal. Narrow on purpose:
        unexpected errors propagate.
        """
        try:
            info = self._targets.get_cached(workspace_id)
            runtime = self._targets.get_runtime(workspace_id)
        except (ValueError, RuntimeError):
            return None
        if not info.instance_id:
            return None
        return _KillTarget(runtime, info.instance_id)

    async def kill_all_background_processes(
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
        target = self._kill_target(workspace_id)
        if target is None:
            # Unknown workspace, missing runtime or no instance: nothing left
            # to signal; drop tracking after logging the skip.
            logger.warning(
                "background_processes_kill_skipped",
                workspace_id=str(workspace_id),
                reason=reason,
            )
        else:
            await self._kill_entries(target, entries, reason=reason)
        async with self._background_lock:
            self._background_processes.pop(workspace_id, None)
        logger.info(
            "background_processes_killed",
            workspace_id=str(workspace_id),
            count=len(entries),
            reason=reason,
            kill_attempted=target is not None,
        )

    async def _kill_entries(
        self, target: _KillTarget, entries: list[BackgroundProcess], *, reason: str
    ) -> None:
        """TERM every live process, wait the grace, KILL survivors, verify."""
        for entry in entries:
            await _logged_kill_step(
                self._signal_if_alive(target, entry, "TERM"), entry, reason
            )
        # Grace between TERM and KILL (the single-stop protocol).
        elapsed = 0.0
        while elapsed <= BACKGROUND_STOP_GRACE_S:
            if not await self._alive_entries(target, entries, reason=reason):
                break
            await asyncio.sleep(BACKGROUND_STOP_POLL_S)
            elapsed += BACKGROUND_STOP_POLL_S
        for entry in entries:
            await _logged_kill_step(
                self._signal_if_alive(target, entry, "KILL"), entry, reason
            )
        # Final verification: log survivors instead of silently dropping
        # them — a setsid grandchild with its own session can escape even
        # the group kill.
        for entry in entries:
            await _logged_kill_step(
                self._warn_if_survived(target, entry, reason), entry, reason
            )

    async def _alive_entries(
        self, target: _KillTarget, entries: list[BackgroundProcess], *, reason: str
    ) -> list[BackgroundProcess]:
        """Return the entries whose PID still lives (all of them if probes fail)."""
        try:
            return [
                entry
                for entry in entries
                if await self._probe_background_pid(
                    target.runtime, target.instance_id, entry.pid
                )
            ]
        except Exception:
            logger.exception(
                "background_process_kill_failed",
                workspace_id=str(entries[0].workspace_id),
                reason=reason,
            )
            return list(entries)

    async def _signal_if_alive(
        self, target: _KillTarget, entry: BackgroundProcess, signal: str
    ) -> None:
        """Signal one process group when its PID is still alive."""
        runtime, instance_id = target.runtime, target.instance_id
        if await self._probe_background_pid(runtime, instance_id, entry.pid):
            await self._kill_background_pid(runtime, instance_id, entry.pid, signal)

    async def _warn_if_survived(
        self, target: _KillTarget, entry: BackgroundProcess, reason: str
    ) -> None:
        """Log a process that survived the group kill."""
        if await self._probe_background_pid(
            target.runtime, target.instance_id, entry.pid
        ):
            logger.warning(
                "background_process_survived_kill_all",
                workspace_id=str(entry.workspace_id),
                process_id=entry.process_id,
                pid=entry.pid,
                reason=reason,
            )


@dataclass(frozen=True)
class _KillTarget:
    """The runtime and instance whose processes a bulk kill signals."""

    runtime: RuntimeBackend
    instance_id: str


async def _logged_kill_step(
    step: Awaitable[None], entry: BackgroundProcess, reason: str
) -> None:
    """Await one kill step; a failure is logged and the next step still runs."""
    try:
        await step
    except Exception:
        logger.exception(
            "background_process_kill_failed",
            workspace_id=str(entry.workspace_id),
            process_id=entry.process_id,
            reason=reason,
        )
