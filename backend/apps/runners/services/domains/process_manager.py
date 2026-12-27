"""Start, restart, stop, delete and read workspace background processes."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import structlog
from asgiref.sync import sync_to_async
from django.db import IntegrityError

from apps.runners.enums import ProcessStatus
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from apps.runners.repositories.processes import (
    NewProcess,
    ProcessRestart,
    StoredProcess,
)
from apps.runners.services.infra.frontend_bus import ProcessStatusUpdate
from apps.runners.services.previews import PreviewRegistry
from apps.runners.services.process_lookup import ProcessLookupService
from apps.runners.services.runner_access import reachable
from common.correlation_ids import new_correlation_id
from common.exceptions import ConflictError
from common.generated import realtime_runner as runner_events
from common.utils import generate_uuid
from common.workspace_lifecycle import WorkspaceStatus

from .process_rpc import ProcessRpc, process_log_paths
from .process_state import ProcessStateService

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.runners.models.runners import Runner
    from apps.runners.models.workspaces import Workspace, WorkspaceProcess
    from apps.runners.services.infra.context import RunnerInfra
    from apps.runners.services.ports import RunnerRepositories

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ProcessLaunch:
    """A background process to start, or to restart under its name."""

    command: str
    #: The identity of the process within its workspace (kind scope).
    name: str
    workdir: str = "/workspace"
    env: Mapping[str, str] = field(default_factory=dict[str, str])
    #: ``persistent`` (default) or session-scoped ``temp``.
    kind: str | None = None
    session_id: uuid.UUID | str | None = None


@dataclass(frozen=True)
class _ProcessRun:
    """A validated launch and the row and run number it uses."""

    name: str
    command: str
    workdir: str
    env: dict[str, str]
    kind: str
    session_id: uuid.UUID | None
    process_id: uuid.UUID = field(default_factory=uuid.uuid4)
    run_count: int = 1


class ProcessManagerService:
    """Workspace background processes (workspace-bound, no auto-restart)."""

    def __init__(
        self,
        repositories: RunnerRepositories,
        infra: RunnerInfra,
        *,
        rpc: ProcessRpc,
        state: ProcessStateService,
        previews: PreviewRegistry | None = None,
    ) -> None:
        """Compose this service without inheriting sibling behavior or state."""
        self.processes = repositories.processes
        self.workspaces = repositories.workspaces
        self.frontend_bus = infra.frontend_bus
        self.ownership = infra.ownership
        self.preview_hosts = infra.preview_hosts
        self.rpc = rpc
        self.state = state
        self.previews = previews or PreviewRegistry(processes=repositories.processes)

    @staticmethod
    def _clean_process_name(name: str | None) -> str:
        """Validate a process name (identity per workspace, case-sensitive).

        Strips surrounding whitespace; empty names and names longer than
        255 characters raise ``ValueError``.
        """
        cleaned = (name or "").strip()
        if not cleaned:
            raise ValueError("name must not be empty")
        if len(cleaned) > 255:
            raise ValueError("name must be at most 255 characters")
        return cleaned

    async def _resolve_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        kind: str | None = None,
        session_id: uuid.UUID | str | None = None,
    ) -> WorkspaceProcess:
        """Resolve a process by id or exact name, scoped to a workspace.

        Temp names require a session; user controls can address temp rows by
        UUID without one. A supplied session excludes other sessions' temps.
        ``kind=None`` prefers own temp names, then persistent names.
        """
        parsed_session = self._coerce_session_id(session_id)
        resolved = await sync_to_async(
            ProcessLookupService(repository=self.processes).resolve
        )(workspace_id, id_or_name, kind=kind, session_id=parsed_session)
        if resolved is None:
            raise WorkspaceNotFoundError(str(id_or_name))
        return resolved

    @staticmethod
    def _coerce_session_id(session_id: uuid.UUID | str | None) -> uuid.UUID | None:
        """Parse an optional session id or raise ValueError."""
        if session_id is None:
            return None
        if isinstance(session_id, uuid.UUID):
            return session_id
        try:
            return uuid.UUID(str(session_id))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Invalid session_id: {session_id}") from exc

    @staticmethod
    def _coerce_process_kind(kind: str | None) -> str:
        """Normalize a process kind (persistent default) or raise ValueError."""
        cleaned = (kind or "persistent").strip().lower()
        if cleaned not in ("persistent", "temp"):
            raise ValueError(f"Invalid process kind: {kind!r}")
        return cleaned

    @staticmethod
    def _assert_not_temp(process: WorkspaceProcess, *, action: str) -> None:
        """Reject user-driven start/restart/delete of temp processes."""
        if str(getattr(process, "kind", "") or "") == "temp":
            raise ConflictError(
                f"Temporary processes cannot be {action} by users; "
                "they live only for their agent session (stop is allowed)."
            )

    async def start_process(
        self,
        workspace_id: uuid.UUID,
        launch: ProcessLaunch,
        *,
        user: User | None = None,
    ) -> WorkspaceProcess:
        """Start a detached background process in a workspace (upsert by name).

        The process ``name`` is the identity within its workspace: a new
        name creates a fresh row, an existing name reuses the same row
        (stable id) with ``run_count + 1`` and a new log file — earlier
        logs are kept. The stored command/workdir config is overwritten
        on a name restart. A still-running row is stopped first (same
        SIGTERM->SIGKILL logic as :meth:`stop_process`); if that stop
        fails the new run is aborted and the DB is left unchanged.
        There is no auto-restart — every run is explicit (same name).

        ``kind="temp"`` creates a session-scoped row instead: the name
        is unique per ``(workspace, name, session_id)`` and requires
        ``session_id``. Temp rows are stopped by the harness cleanup
        hook when the owning run finishes and are never started,
        restarted, or deleted by users (ProcessControlService rejects them).

        Raises:
            WorkspaceNotFoundError: Unknown workspace.
            WorkspaceStateError: Workspace not running / pending deletion.
            RunnerOfflineError: Owning runner is offline.
            ConflictError: Runner reported an error or timed out.
            ValueError: Empty command or name, invalid kind, or temp
                without session_id.
        """
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        runner = self.ownership.ensure_process_dispatchable(workspace)
        run = self._validated_run(launch)
        existing = await self._named_row(workspace_id, run)
        if existing is not None and existing.status == ProcessStatus.RUNNING.value:
            await self.state.stop_running(workspace, existing)
        if existing is not None:
            run = await self._restart_row(existing, run, user)
        else:
            run = await self._create_row(workspace, run, user)

        refreshed, log_path = await self._launch_run(workspace_id, runner, run)
        if refreshed is None:
            raise ConflictError(f"Process record {run.process_id} vanished after start")
        refreshed = await self._with_preview(refreshed)
        self.frontend_bus.push_process_status(
            ProcessStatusUpdate(
                workspace_id=str(workspace_id),
                process_id=str(run.process_id),
                status=ProcessStatus.RUNNING,
                pid=refreshed.pid,
                log_path=log_path,
                run_count=run.run_count,
            )
        )
        logger.info(
            "Started background process %s in workspace %s (pid=%s, run=%s)",
            run.process_id,
            workspace_id,
            refreshed.pid,
            run.run_count,
        )
        return refreshed

    async def _with_preview(self, process: WorkspaceProcess) -> WorkspaceProcess:
        """Return *process* with its preview; the host of a new one is warmed up."""
        previewed = await sync_to_async(self.previews.ensure)(process)
        if previewed.preview_key and previewed.preview_key != process.preview_key:
            self.preview_hosts.warm_up(previewed.preview_key)
        return previewed

    def _validated_run(self, launch: ProcessLaunch) -> _ProcessRun:
        """Clean and check a launch request before anything is stored."""
        name = self._clean_process_name(launch.name)
        command = (launch.command or "").strip()
        if not command:
            raise ValueError("command must not be empty")
        kind = self._coerce_process_kind(launch.kind)
        session = self._coerce_session_id(launch.session_id)
        if kind == "temp" and session is None:
            raise ValueError("session_id is required for temporary processes")
        return _ProcessRun(
            name=name,
            command=command,
            workdir=(launch.workdir or "/workspace").strip() or "/workspace",
            env=dict(launch.env),
            kind=kind,
            session_id=session,
        )

    async def _named_row(
        self, workspace_id: uuid.UUID, run: _ProcessRun
    ) -> WorkspaceProcess | None:
        """Return the row holding the run's name in its kind scope, if any."""
        if run.kind == "temp" and run.session_id is not None:
            return await sync_to_async(self.processes.get_temp_by_name)(
                workspace_id, run.name, run.session_id
            )
        return await sync_to_async(self.processes.get_by_name)(workspace_id, run.name)

    async def _restart_row(
        self, row: WorkspaceProcess, run: _ProcessRun, user: User | None
    ) -> _ProcessRun:
        """Reuse a named row for the next run with the new command."""
        run = replace(run, process_id=row.id, run_count=max(row.run_count or 0, 0) + 1)
        await sync_to_async(self.processes.update_for_restart)(
            run.process_id,
            ProcessRestart(
                command=run.command,
                workdir=run.workdir,
                run_count=run.run_count,
                created_by=user,
                session_id=run.session_id,
            ),
        )
        return run

    async def _create_row(
        self, workspace: Workspace, run: _ProcessRun, user: User | None
    ) -> _ProcessRun:
        """Create the row of a new name, or take over a concurrent winner."""
        run = replace(run, process_id=generate_uuid(), run_count=1)
        try:
            await sync_to_async(self.processes.create)(
                NewProcess(
                    process_id=run.process_id,
                    workspace=workspace,
                    command=run.command,
                    workdir=run.workdir,
                    name=run.name,
                    created_by=user,
                    session_id=run.session_id,
                    run_count=run.run_count,
                    kind=run.kind,
                )
            )
        except IntegrityError:
            # Race: a concurrent start won the unique name slot — retry once
            # as a restart of the winner (same kind scope).
            winner = await self._named_row(workspace.id, run)
            if winner is None:
                raise
            if winner.status == ProcessStatus.RUNNING.value:
                await self.state.stop_running(workspace, winner)
                winner = (
                    await sync_to_async(self.processes.get_by_id)(winner.id) or winner
                )
            return await self._restart_row(winner, run, user)
        return run

    async def _launch_run(
        self, workspace_id: uuid.UUID, runner: Runner, run: _ProcessRun
    ) -> tuple[WorkspaceProcess | None, str]:
        """Start one run on the runner and store its pid and log path.

        Returns the reloaded row and the log path. A refused or unanswered
        start marks the run FAILED and raises.
        """
        process_id, run_count = run.process_id, run.run_count
        log_path_abs, exit_path_abs = process_log_paths(process_id, run_count)
        request_id = new_correlation_id()
        try:
            result = await self.rpc.call(
                request_id=request_id,
                event=runner_events.HARNESS_PROCESS_START,
                payload={
                    "request_id": request_id,
                    "workspace_id": str(workspace_id),
                    "process_id": str(process_id),
                    "command": run.command,
                    "workdir": run.workdir,
                    "env": run.env,
                    "name": run.name,
                    "log_path": log_path_abs,
                    "exit_path": exit_path_abs,
                    "run_count": run_count,
                },
                runner=runner,
                budget_seconds=self.rpc.RPC_TIMEOUT_SECONDS,
            )
        except (ConflictError, RunnerOfflineError, RuntimeError):
            await self._mark_start_failed(workspace_id, process_id, run_count)
            raise
        error = result.get("error")
        if error:
            await self._mark_start_failed(workspace_id, process_id, run_count)
            raise ConflictError(f"Runner failed to start process: {error}")
        pid = result.get("pid")
        log_path = str(result.get("log_path") or "") or log_path_abs
        await sync_to_async(self.processes.update_status)(
            process_id,
            status=ProcessStatus.RUNNING,
            pid=int(pid) if pid is not None else None,
            log_path=log_path or None,
        )
        return await sync_to_async(self.processes.get_by_id)(process_id), log_path

    async def _mark_start_failed(
        self, workspace_id: uuid.UUID, process_id: uuid.UUID, run_count: int
    ) -> None:
        await sync_to_async(self.processes.mark_finished)(
            process_id,
            status=ProcessStatus.FAILED,
            exit_code=None,
        )
        self.frontend_bus.push_process_status(
            ProcessStatusUpdate(
                workspace_id=str(workspace_id),
                process_id=str(process_id),
                status=ProcessStatus.FAILED,
                run_count=run_count,
            )
        )

    async def restart_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        user: User | None = None,
        session_id: uuid.UUID | str | None = None,
    ) -> WorkspaceProcess:
        """Restart a named process on the same row (stable id, new log).

        Reuses the stored command/workdir (no overwrite, unlike
        :meth:`start_process` with the same name). A still-running row is
        stopped first; old logs are kept (new ``_r<run>`` log path).

        Temp rows only restart from within their owning session
        (``session_id`` must match). ProcessControlService rejects user-driven
        restarts; a plain restart without ``session_id`` never touches temp rows.
        """
        parsed_session = self._coerce_session_id(session_id)
        stored = await self._resolve_process(
            workspace_id, id_or_name, session_id=parsed_session
        )
        if stored.kind == "temp" and (
            parsed_session is None or stored.session_id != parsed_session
        ):
            raise WorkspaceNotFoundError(str(id_or_name))
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        self.ownership.ensure_process_dispatchable(workspace)

        current = stored
        if current.status == ProcessStatus.RUNNING.value:
            current = await self.state.stop_running(workspace, current)
            current = (
                await sync_to_async(self.processes.get_by_id)(current.id) or current
            )

        run = await self._restart_row(
            current,
            _ProcessRun(
                name=current.name,
                command=current.command,
                workdir=current.workdir,
                env={},
                kind=current.kind,
                session_id=parsed_session,
            ),
            user,
        )
        run_count, process_id = run.run_count, run.process_id
        refreshed, log_path = await self._launch_run(
            workspace_id, workspace.runner, run
        )
        process = await self._with_preview(refreshed or current)
        self.frontend_bus.push_process_status(
            ProcessStatusUpdate(
                workspace_id=str(workspace_id),
                process_id=str(process_id),
                status=ProcessStatus.RUNNING,
                pid=process.pid,
                log_path=log_path,
                run_count=run_count,
            )
        )
        logger.info(
            "Restarted background process %s in workspace %s (pid=%s, run=%s)",
            process_id,
            workspace_id,
            process.pid,
            run_count,
        )
        return process

    async def delete_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
    ) -> uuid.UUID:
        """Delete a process row by id or name (stops it first if running).

        Temp rows cannot be deleted (they stay in the DB as finished
        rows); use :meth:`stop_process` instead.

        Returns the deleted process id. Pushes ``process:removed``.
        """
        stored = await self._resolve_process(workspace_id, id_or_name)
        self._assert_not_temp(stored, action="deleted")
        if stored.status == ProcessStatus.RUNNING.value:
            workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
            if workspace is None:
                raise WorkspaceNotFoundError(str(workspace_id))
            self.ownership.ensure_process_dispatchable(workspace)
            await self.state.stop_running(workspace, stored)
        process_id = stored.id
        await sync_to_async(self.processes.delete_for_workspace)(
            process_id, workspace_id
        )
        self.frontend_bus.push_process_removed(
            workspace_id=str(workspace_id),
            process_id=str(process_id),
        )
        logger.info(
            "Deleted background process %s in workspace %s",
            process_id,
            workspace_id,
        )
        return process_id

    async def _refresh_live(self, workspace_id: uuid.UUID) -> None:
        """Reconcile the workspace's process rows with its online runner."""
        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        self.ownership.ensure_workspace_available(workspace)
        if (
            workspace.status == WorkspaceStatus.RUNNING.value
            and workspace.runner.is_online
        ):
            await self.state.refresh_from_runner(workspace)

    async def list_processes(
        self,
        workspace_id: uuid.UUID,
        *,
        kinds: tuple[str, ...] | None = None,
        running_only: bool = False,
        session_id: uuid.UUID | str | None = None,
        live: bool = True,
    ) -> list[WorkspaceProcess]:
        """Return DB processes, optionally reconciling against live runner state.

        ``live`` defaults to True to preserve the existing MCP/service behavior.
        Callers serving frequent UI polls can disable it; heartbeat updates DB
        state every 15 seconds. Live lookup falls back to DB on runner errors.

        ``session_id`` scopes temp rows to one agent session (the agent
        only sees its own temps); persistent rows are always included.
        ``kinds``/``running_only`` further restrict the result.
        ProcessControlService applies user visibility separately, keeping all
        persistent rows but hiding finished temps without deleting their history.
        """
        if live:
            await self._refresh_live(workspace_id)

        def stored() -> list[WorkspaceProcess]:
            if self.workspaces.get_runner_id(workspace_id) is None:
                raise WorkspaceNotFoundError(str(workspace_id))
            return list(
                self.processes.list_by_workspace(
                    workspace_id, kinds=kinds, running_only=running_only
                )
            )

        rows = await sync_to_async(stored)()
        parsed_session = self._coerce_session_id(session_id)
        if parsed_session is None:
            return rows
        return [
            row
            for row in rows
            if str(getattr(row, "kind", "") or "") != "temp"
            or row.session_id == parsed_session
        ]

    def stored_processes(
        self, workspace_id: uuid.UUID, *, kinds: tuple[str, ...]
    ) -> list[StoredProcess]:
        """Return the stored state of the workspace's processes of *kinds*.

        Heartbeats refresh it every 15 seconds; an unknown workspace has none.
        """
        return self.processes.list_stored(workspace_id, kinds=kinds)

    async def get_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        session_id: uuid.UUID | str | None = None,
    ) -> WorkspaceProcess:
        """Return one process scoped to a workspace, live-merged when online.

        ``id_or_name`` accepts a process UUID or the exact process name
        (resolved via :meth:`_resolve_process`). A temp row only resolves
        within its owning session (``session_id`` must match); a foreign
        temp id/name raises NotFound.
        """
        parsed_session = self._coerce_session_id(session_id)
        process = await self._resolve_process(
            workspace_id, id_or_name, session_id=parsed_session
        )
        if (
            process.status == ProcessStatus.RUNNING.value
            and process.pid is not None
            and process.workspace.status == WorkspaceStatus.RUNNING.value
            and process.workspace.runner.is_online
        ):
            self.ownership.ensure_workspace_available(process.workspace)
            process = await self.state.refresh_process(process)
        return process

    async def stop_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: uuid.UUID | str,
        *,
        session_id: uuid.UUID | str | None = None,
    ) -> WorkspaceProcess:
        """Stop a tracked background process (SIGTERM, then SIGKILL after grace).

        Already-finished records are returned unchanged (idempotent).
        ``id_or_name`` accepts a process UUID or the exact process name
        (resolved via :meth:`_resolve_process`). Temp rows stop like any
        other process — from the owning session via the agent, or by id
        from the user UI; a foreign temp id/name raises NotFound.
        """
        parsed_session = self._coerce_session_id(session_id)
        stored = await self._resolve_process(
            workspace_id, id_or_name, session_id=parsed_session
        )
        if stored.status != ProcessStatus.RUNNING.value:
            return stored

        workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
        if workspace is None:
            raise WorkspaceNotFoundError(str(workspace_id))
        self.ownership.ensure_process_dispatchable(workspace)
        return await self.state.stop_running(workspace, stored)

    async def stop_session_processes(
        self,
        workspace_id: uuid.UUID,
        session_id: uuid.UUID | str,
        *,
        kind: str = "temp",
        reason: str = "session_finished",
    ) -> list[WorkspaceProcess]:
        """Stop all RUNNING rows of one agent session (cleanup hook).

        Best-effort per row: each stop is attempted individually, failures
        are logged and do not abort the remaining stops. Already-finished
        rows are returned unchanged by :meth:`stop_process`. Finished rows
        are kept in the DB (never deleted here). Idempotent — a second
        call for the same session finds no RUNNING rows and is a no-op.

        Returns the final records (stopped or already finished).
        """
        parsed_session = self._coerce_session_id(session_id)
        if parsed_session is None:
            raise ValueError("session_id is required")
        parsed_kind = self._coerce_process_kind(kind)
        rows = await sync_to_async(list)(
            self.processes.list_running_session_processes(
                workspace_id, parsed_session, kind=parsed_kind
            )
        )
        stopped: list[WorkspaceProcess] = []
        for row in rows:
            try:
                # Internal session cleanup is not a user live interaction.
                # Preserve it during lifecycle holds; runner results and cleanup
                # must remain able to settle their existing process records.
                workspace = await sync_to_async(self.workspaces.get_by_id)(workspace_id)
                if workspace is None:
                    raise WorkspaceNotFoundError(str(workspace_id))
                reachable(workspace.runner)
                final = await self.state.stop_running(workspace, row)
            except (ConflictError, RunnerOfflineError, RuntimeError) as exc:
                logger.warning(
                    "session process cleanup stop failed",
                    workspace_id=str(workspace_id),
                    session_id=str(parsed_session),
                    process_id=str(row.id),
                    reason=reason,
                    error_type=type(exc).__name__,
                )
                continue
            except Exception:
                logger.exception(
                    "session process cleanup stop failed",
                    workspace_id=str(workspace_id),
                    session_id=str(parsed_session),
                    process_id=str(row.id),
                    reason=reason,
                    secret_safe=True,
                )
                continue
            stopped.append(final)
        if stopped:
            logger.info(
                "Stopped %d session process(es) for session %s (%s)",
                len(stopped),
                parsed_session,
                reason,
            )
        return stopped
