"""Persisted process state: stop outcomes, runner verification and reconciliation."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.runners.domain.json_guards import is_array, is_object
from apps.runners.enums import ProcessStatus
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from apps.runners.services.infra.frontend_bus import ProcessStatusUpdate
from common.correlation_ids import new_correlation_id
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.generated.realtime_runner import JsonObject, JsonValue

from .process_rpc import ProcessRpc, process_log_paths

if TYPE_CHECKING:
    from apps.runners.models.workspaces import Workspace, WorkspaceProcess
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories

logger = structlog.get_logger(__name__)


class ProcessStateService:
    """Keep process rows in line with what runners report and verify."""

    #: Max vanished candidates sent in one process_verify RPC. Mirrors the
    #: runner-side cap (``_BACKGROUND_VERIFY_MAX_ENTRIES``); larger sets
    #: are chunked into multiple RPCs.
    VERIFY_BATCH_SIZE = runner_events.PROCESS_VERIFY_MAX_ENTRIES
    #: Max age of a RUNNING row that never got a pid (start RPC never
    #: acknowledged, e.g. backend restart during start). Older rows are
    #: swept to FAILED so they cannot stay RUNNING forever.
    UNCONFIRMED_MAX_AGE_SECONDS = 2 * ProcessRpc.RPC_TIMEOUT_SECONDS

    def __init__(
        self, repositories: RunnerRepositories, infra: RunnerInfra, *, rpc: ProcessRpc
    ) -> None:
        """Compose this service from explicit collaborators."""
        self.processes = repositories.processes
        self.workspaces = repositories.workspaces
        self.frontend_bus = infra.frontend_bus
        self.harness = infra.harness
        self.ownership = infra.ownership
        self.rpc = rpc

    async def stop_running(
        self,
        workspace: Workspace,
        stored: WorkspaceProcess,
    ) -> WorkspaceProcess:
        """Stop a RUNNING record via the runner (SIGTERM, then SIGKILL).

        Shared by the stop, start (restart via the same name), restart and
        delete commands of :class:`.process_manager.ProcessManagerService`.
        A runner-side "not found" is treated as already gone (EXITED);
        other errors propagate and the DB is left to the caller.
        """
        workspace_id = workspace.id
        process_id = stored.id
        request_id = new_correlation_id()
        result = await self.rpc.call(
            request_id=request_id,
            event=runner_events.HARNESS_PROCESS_STOP,
            payload={
                "request_id": request_id,
                "workspace_id": str(workspace_id),
                "process_id": str(process_id),
            },
            runner=workspace.runner,
            budget_seconds=self.rpc.RPC_TIMEOUT_SECONDS,
        )

        error = result.get("error")
        if error:
            if "not found" in str(error).lower():
                # The runner lost tracking (e.g. restart) but the OS
                # process may still live: verify once — a reattached
                # "running" answer means the stop must be retried
                # against the revived entry instead of marking EXITED.
                verified = await self.verify(workspace, [stored])
                live_status = str(
                    (verified.get(str(process_id)) or {}).get("status") or ""
                )
                if live_status == "running":
                    logger.info(
                        "Process %s reattached on runner during stop, retrying stop",
                        process_id,
                    )
                    retry_request_id = new_correlation_id()
                    result = await self.rpc.call(
                        request_id=retry_request_id,
                        event=runner_events.HARNESS_PROCESS_STOP,
                        payload={
                            "request_id": retry_request_id,
                            "workspace_id": str(workspace_id),
                            "process_id": str(process_id),
                        },
                        runner=workspace.runner,
                        budget_seconds=self.rpc.RPC_TIMEOUT_SECONDS,
                    )
                    retry_error = result.get("error")
                    if retry_error:
                        if "not found" in str(retry_error).lower():
                            return await self._mark_vanished(workspace, stored)
                        raise ConflictError(
                            f"Runner failed to stop process: {retry_error}"
                        )
                    return await self._mark_stopped(workspace, stored, result)
                # Verify confirms the process is gone (exited/unknown)
                # or the verify itself failed: fall through to EXITED
                # only when the process is really gone; a verify
                # timeout keeps the row RUNNING (fail-open, DB fallback).
                if live_status in ("exited", "unknown"):
                    return await self._mark_vanished(
                        workspace,
                        stored,
                        exit_code=(verified.get(str(process_id)) or {}).get(
                            "exit_code"
                        ),
                    )
                return stored
            raise ConflictError(f"Runner failed to stop process: {error}")

        return await self._mark_stopped(workspace, stored, result)

    async def _mark_stopped(
        self,
        workspace: Workspace,
        stored: WorkspaceProcess,
        result: JsonObject,
    ) -> WorkspaceProcess:
        """Persist a successful stop reply (EXITED vs KILLED mapping)."""
        workspace_id = workspace.id
        process_id = stored.id
        live_exit = result.get("exit_code")
        exit_code = int(live_exit) if live_exit is not None else None
        status = (
            ProcessStatus.EXITED
            if str(result.get("status") or "") == "exited"
            else ProcessStatus.KILLED
        )
        await sync_to_async(self.processes.mark_finished)(
            process_id,
            status=status,
            exit_code=exit_code,
        )
        self.frontend_bus.push_process_status(
            ProcessStatusUpdate(
                workspace_id=str(workspace_id),
                process_id=str(process_id),
                status=status,
                exit_code=exit_code,
                pid=stored.pid,
                run_count=stored.run_count,
            )
        )
        logger.info(
            "Stopped background process %s in workspace %s (status=%s)",
            process_id,
            workspace_id,
            status,
        )
        refreshed = await sync_to_async(self.processes.get_for_workspace)(
            process_id, workspace_id
        )
        return refreshed or stored

    async def _mark_vanished(
        self,
        workspace: Workspace,
        stored: WorkspaceProcess,
        *,
        exit_code: int | None = None,
    ) -> WorkspaceProcess:
        """Mark a RUNNING row EXITED after the runner confirmed it is gone."""
        workspace_id = workspace.id
        process_id = stored.id
        await sync_to_async(self.processes.mark_finished)(
            process_id,
            status=ProcessStatus.EXITED,
            exit_code=exit_code,
        )
        self.frontend_bus.push_process_status(
            _exit_status(
                workspace_id, process_id, exit_code, stored.pid, stored.run_count
            )
        )
        refreshed = await sync_to_async(self.processes.get_for_workspace)(
            process_id, workspace_id
        )
        return refreshed or stored

    @staticmethod
    def _verify_candidates(
        processes: list[WorkspaceProcess],
    ) -> list[JsonObject]:
        """Build ``expected`` payloads for a process_verify RPC."""
        candidates: list[JsonObject] = []
        for process in processes:
            if process.pid is None:
                continue
            try:
                process_uuid = uuid.UUID(str(process.id))
            except (ValueError, TypeError, AttributeError):
                continue
            log_path_abs, exit_path_abs = process_log_paths(
                process_uuid, process.run_count or 1
            )
            candidates.append(
                {
                    "process_id": str(process.id),
                    "pid": process.pid,
                    "log_path": process.log_path or log_path_abs,
                    "exit_path": exit_path_abs,
                    "command": process.command or "",
                    "workdir": process.workdir or "/workspace",
                    "name": process.name or "",
                }
            )
        return candidates

    async def verify(
        self,
        workspace: Workspace,
        processes: list[WorkspaceProcess],
    ) -> dict[str, JsonObject]:
        """Verify vanished candidates via ``harness:process_verify`` RPC.

        Returns ``{process_id: verify_result}``. An empty dict means the
        verify failed (timeout/offline/error) — callers must keep the DB
        rows RUNNING in that case (fail-open, never mark EXITED on a
        failed verify).
        """
        candidates = self._verify_candidates(processes)
        if not candidates:
            return {}
        runner = workspace.runner
        merged: dict[str, JsonObject] = {}
        try:
            self.ownership.ensure_workspace_available(workspace)
            for offset in range(0, len(candidates), self.VERIFY_BATCH_SIZE):
                batch = candidates[offset : offset + self.VERIFY_BATCH_SIZE]
                request_id = new_correlation_id()
                result = await self.rpc.call(
                    request_id=request_id,
                    event=runner_events.HARNESS_PROCESS_VERIFY,
                    payload={
                        "request_id": request_id,
                        "workspace_id": str(workspace.id),
                        "expected": batch,
                    },
                    runner=runner,
                    budget_seconds=self.rpc.LIVE_TIMEOUT_SECONDS,
                )
                if result.get("error"):
                    logger.warning(
                        "Process verify failed for workspace %s: %s",
                        workspace.id,
                        result.get("error"),
                    )
                    return {}
                reported = result.get("processes") or list[JsonValue]()
                if not is_array(reported):
                    return {}
                for entry in reported:
                    if is_object(entry) and entry.get("process_id"):
                        merged[str(entry["process_id"])] = entry
        except (ConflictError, RunnerOfflineError, RuntimeError) as exc:
            logger.debug(
                "Process verify unavailable for workspace %s: %s",
                workspace.id,
                type(exc).__name__,
            )
            return {}
        return merged

    async def refresh_from_runner(self, workspace: Workspace) -> None:
        """Merge the runner's live process list into the rows of *workspace*.

        Falls back to the stored rows when the runner cannot answer.
        """
        try:
            request_id = new_correlation_id()
            result = await self.rpc.call(
                request_id=request_id,
                event=runner_events.HARNESS_PROCESS_LIST,
                payload={
                    "request_id": request_id,
                    "workspace_id": str(workspace.id),
                },
                runner=workspace.runner,
                budget_seconds=self.rpc.LIVE_TIMEOUT_SECONDS,
            )
            if not result.get("error"):
                reported = result.get("processes") or list[JsonValue]()
                if is_array(reported):
                    _, vanished = await sync_to_async(
                        self.reconcile_workspace_processes
                    )(str(workspace.id), reported)
                    # Vanished rows may still live on the runner
                    # (restart wiped tracking): verify once — live
                    # rows reattach as RUNNING, dead rows become
                    # EXITED, unverifiable rows stay RUNNING.
                    if vanished:
                        await self.reverify_vanished_processes(workspace.id, vanished)
                    await sync_to_async(self.sweep_unconfirmed_processes)(
                        str(workspace.id)
                    )
        except (ConflictError, RunnerOfflineError, RuntimeError):
            logger.debug(
                "Live process list unavailable for workspace %s, falling back to DB",
                workspace.id,
            )

    async def refresh_process(self, process: WorkspaceProcess) -> WorkspaceProcess:
        """Return *process*, marked exited when the runner reports it gone."""
        workspace_id = process.workspace_id
        process_id = process.id
        try:
            request_id = new_correlation_id()
            result = await self.rpc.call(
                request_id=request_id,
                event=runner_events.HARNESS_PROCESS_GET,
                payload={
                    "request_id": request_id,
                    "workspace_id": str(workspace_id),
                    "process_id": str(process_id),
                },
                runner=process.workspace.runner,
                budget_seconds=self.rpc.LIVE_TIMEOUT_SECONDS,
            )
            live = result.get("process") or dict[str, JsonValue]()
            if is_object(live) and not result.get("error"):
                exited, exit_code = _reported_exit(live)
                if exited:
                    await sync_to_async(self.processes.mark_finished)(
                        process_id,
                        status=ProcessStatus.EXITED,
                        exit_code=exit_code,
                    )
                    self.frontend_bus.push_process_status(
                        _exit_status(workspace_id, process_id, exit_code, process.pid)
                    )
                    refreshed = await sync_to_async(self.processes.get_for_workspace)(
                        process_id, workspace_id
                    )
                    process = refreshed or process
        except (ConflictError, RunnerOfflineError, RuntimeError):
            logger.debug(
                "Live process lookup unavailable for %s, using DB record",
                process_id,
            )

        return process

    async def reverify_vanished_processes(
        self,
        workspace_id: uuid.UUID,
        vanished: list[WorkspaceProcess],
    ) -> list[uuid.UUID]:
        """Verify vanished rows and apply the outcome (async, RPC path).

        Rows the runner reattached as ``running`` are revived to RUNNING
        (pid/log_path refreshed, frontend push); rows confirmed
        ``exited``/``unknown`` become EXITED; rows the verify could not
        confirm stay RUNNING (fail-open). Returns IDs of changed rows.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        if not vanished:
            return []
        verified = await self.verify(workspace, vanished)
        changed: list[uuid.UUID] = []
        for process in vanished:
            key = str(process.id)
            live = verified.get(key)
            if live is None:
                continue
            live_status = str(live.get("status") or "")
            if live_status == "running":
                live_pid = live.get("pid")
                try:
                    pid = int(live_pid) if live_pid is not None else process.pid
                except (TypeError, ValueError):
                    pid = process.pid
                await sync_to_async(self.processes.update_status)(
                    process.id,
                    status=ProcessStatus.RUNNING,
                    pid=pid,
                )
                refreshed = await sync_to_async(self.processes.get_by_id)(process.id)
                current = refreshed or process
                self.frontend_bus.push_process_status(
                    ProcessStatusUpdate(
                        workspace_id=str(workspace_id),
                        process_id=key,
                        status=ProcessStatus.RUNNING,
                        pid=current.pid,
                        log_path=current.log_path or None,
                        run_count=current.run_count,
                    )
                )
                logger.info(
                    "Process %s reattached on runner (pid=%s)",
                    process.id,
                    current.pid,
                )
                changed.append(process.id)
            elif live_status in ("exited", "unknown"):
                live_exit = live.get("exit_code")
                try:
                    exit_code = int(live_exit) if live_exit is not None else None
                except (TypeError, ValueError):
                    exit_code = None
                # "unknown" without an exit code means the runner probed
                # and found nothing — the process is gone.
                await sync_to_async(self.processes.mark_finished)(
                    process.id,
                    status=ProcessStatus.EXITED,
                    exit_code=exit_code,
                )
                self.frontend_bus.push_process_status(
                    ProcessStatusUpdate(
                        workspace_id=str(workspace_id),
                        process_id=key,
                        status=ProcessStatus.EXITED,
                        exit_code=exit_code,
                        pid=process.pid,
                    )
                )
                logger.info(
                    "Process %s vanished from runner report, marking exited",
                    process.id,
                )
                changed.append(process.id)
        return changed

    def sweep_unconfirmed_processes(
        self,
        workspace_id: str,
        *,
        max_age_seconds: float | None = None,
    ) -> list[uuid.UUID]:
        """Fail stale RUNNING rows that never got a pid (sync).

        A row without pid means the start RPC was never acknowledged
        (e.g. backend restart mid-start). Such rows are skipped by
        :meth:`reconcile_workspace_processes` forever; this sweeper
        fails them once they are older than *max_age_seconds* so they
        cannot stay RUNNING indefinitely. Pushes frontend updates per
        change. Returns IDs of changed processes.
        """
        try:
            workspace_uuid = uuid.UUID(str(workspace_id))
        except (ValueError, TypeError):
            return []
        limit = (
            self.UNCONFIRMED_MAX_AGE_SECONDS
            if max_age_seconds is None
            else max_age_seconds
        )
        cutoff = timezone.now() - timedelta(seconds=limit)
        changed: list[uuid.UUID] = []
        running = list(self.processes.list_running_by_workspace(workspace_uuid))
        for process in running:
            if process.pid is not None:
                continue
            started_at = getattr(process, "started_at", None)
            if started_at is not None and started_at >= cutoff:
                continue
            self.processes.mark_finished(
                process.id,
                status=ProcessStatus.FAILED,
                exit_code=None,
            )
            self.frontend_bus.push_process_status(
                ProcessStatusUpdate(
                    workspace_id=str(workspace_id),
                    process_id=str(process.id),
                    status=ProcessStatus.FAILED,
                    pid=None,
                )
            )
            logger.info(
                "Process %s never confirmed start (pid=None), marking failed",
                process.id,
            )
            changed.append(process.id)
        return changed

    def reconcile_workspace_processes(
        self,
        workspace_id: str,
        reported: Sequence[object],
    ) -> tuple[list[uuid.UUID], list[WorkspaceProcess]]:
        """Reconcile DB running processes with a runner heartbeat list (sync).

        *reported* holds ``{process_id, status, exit_code, pid}`` dicts.
        Running records the runner reports as exited become exited.
        Running records missing from the report (e.g. after a runner
        restart that wiped in-memory tracking) are **not** marked
        finished here — they are returned as *vanished* candidates so
        the async caller can verify them against the runner via
        ``harness:process_verify`` (which reattaches live processes).
        See :meth:`reverify_vanished_processes`.
        Records without a confirmed pid are skipped — the runner has not
        acknowledged their start yet (see :meth:`sweep_unconfirmed_processes`
        for the stale-row sweeper). Pushes frontend updates per change.

        Returns ``(changed_ids, vanished_processes)``.
        """
        try:
            workspace_uuid = uuid.UUID(str(workspace_id))
        except (ValueError, TypeError):
            return [], []
        by_id: dict[str, JsonObject] = {}
        for entry in reported or []:
            if is_object(entry) and entry.get("process_id"):
                by_id[str(entry["process_id"])] = entry

        changed: list[uuid.UUID] = []
        vanished: list[WorkspaceProcess] = []
        running = list(self.processes.list_running_by_workspace(workspace_uuid))
        for process in running:
            if process.pid is None:
                continue
            live = by_id.get(str(process.id))
            if live is None:
                # Vanished from the runner report: do NOT mark exited
                # here (runner restart wipes in-memory tracking while
                # the OS process lives on). The async caller verifies
                # these candidates via harness:process_verify.
                vanished.append(process)
                continue
            exited, exit_code = _reported_exit(live)
            if exited:
                self.processes.mark_finished(
                    process.id,
                    status=ProcessStatus.EXITED,
                    exit_code=exit_code,
                )
                self.frontend_bus.push_process_status(
                    _exit_status(workspace_id, process.id, exit_code, process.pid)
                )
                logger.info(
                    "Process %s exited on runner (exit_code=%s)",
                    process.id,
                    exit_code,
                )
                changed.append(process.id)
        return changed, vanished

    def mark_processes_killed(
        self, workspace_id: str, *, reason: str = "workspace_stopped"
    ) -> int:
        """Mark all running processes of a workspace killed (sync).

        Called on workspace stop/remove — processes are workspace-bound
        and die with it. Pushes a frontend update per process.
        """
        try:
            workspace_uuid = uuid.UUID(str(workspace_id))
        except (ValueError, TypeError):
            return 0
        running = list(self.processes.list_running_by_workspace(workspace_uuid))
        if not running:
            return 0
        self.processes.mark_processes_killed(
            workspace_uuid,
            status=ProcessStatus.KILLED,
        )
        for process in running:
            self.frontend_bus.push_process_status(
                ProcessStatusUpdate(
                    workspace_id=str(workspace_id),
                    process_id=str(process.id),
                    status=ProcessStatus.KILLED,
                    pid=process.pid,
                )
            )
        logger.info(
            "Marked %d processes killed for workspace %s (%s)",
            len(running),
            workspace_id,
            reason,
        )
        # Streams are workspace-bound too: fail them so harness waiters
        # surface the lifecycle event instead of hanging.
        try:
            self.harness().fail_streams(
                lambda stream_workspace_id: stream_workspace_id == str(workspace_id),
                f"workspace {workspace_id} lifecycle: {reason}",
            )
        except Exception:
            logger.exception(
                "Failed failing streams for workspace %s",
                workspace_id,
                secret_safe=True,
            )
        return len(running)


def _reported_exit(live: JsonObject) -> tuple[bool, int | None]:
    """Tell whether a runner's live process record reports an exit, and its code."""
    status = str(live.get("status") or "")
    exit_code = live.get("exit_code")
    exited = status == "exited" or (status == "unknown" and exit_code is not None)
    return exited, int(exit_code) if exit_code is not None else None


def _exit_status(
    workspace_id: uuid.UUID | str,
    process_id: uuid.UUID | str,
    exit_code: int | None,
    pid: int | None,
    run_count: int | None = None,
) -> ProcessStatusUpdate:
    """Describe a process the runner reported exited, as the frontend shows it."""
    return ProcessStatusUpdate(
        workspace_id=str(workspace_id),
        process_id=str(process_id),
        status=ProcessStatus.EXITED,
        exit_code=exit_code,
        pid=pid,
        run_count=run_count,
    )
