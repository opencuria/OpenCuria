"""Workspace background process rows."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone

from apps.runners.enums import ProcessStatus
from apps.runners.exceptions import WorkspaceStateError
from apps.runners.models.workspaces import Workspace, WorkspaceProcess
from apps.runners.repositories.locking import lock_runner
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus

if TYPE_CHECKING:
    from apps.accounts.models import User


class PreviewFacts(NamedTuple):
    """What a preview's host needs to know of its process."""

    preview_key: str | None
    preview_port: int | None
    process_id: uuid.UUID
    process_name: str
    workspace_id: uuid.UUID
    organization_id: uuid.UUID


class StoredProcess(NamedTuple):
    """The stored state of a process, without its relations."""

    id: uuid.UUID
    name: str
    kind: str
    status: str
    pid: int | None
    exit_code: int | None
    log_path: str


@dataclass(frozen=True)
class NewProcess:
    """A process row to create in running state."""

    process_id: uuid.UUID
    workspace: Workspace
    command: str
    workdir: str = "/workspace"
    name: str = ""
    created_by: User | None = None
    session_id: uuid.UUID | None = None
    run_count: int = 1
    kind: str = "persistent"


@dataclass(frozen=True)
class ProcessRestart:
    """The next run of an existing process row (fresh log, no pid yet)."""

    command: str
    workdir: str
    run_count: int
    #: Kept when None, like the session of a persistent row.
    created_by: User | None = None
    session_id: uuid.UUID | None = None


class WorkspaceProcessRepository:
    """Data access for WorkspaceProcess records."""

    @staticmethod
    def snapshot_definitions(workspace_id: uuid.UUID) -> list[dict[str, str]]:
        """Snapshot persistent start configuration, never session or runtime state."""
        return list(
            WorkspaceProcess.objects.filter(
                workspace_id=workspace_id, kind="persistent"
            )
            .order_by("name")
            .values("name", "command", "workdir")
        )

    @staticmethod
    def restore_definitions(
        workspace: Workspace,
        definitions: list[dict[str, str]],
        *,
        created_by: User | None = None,
    ) -> None:
        """Create never-started processes in a new workspace from an image snapshot."""
        WorkspaceProcess.objects.bulk_create(
            [
                WorkspaceProcess(
                    workspace=workspace,
                    name=definition["name"],
                    command=definition["command"],
                    workdir=definition["workdir"],
                    kind="persistent",
                    status=ProcessStatus.EXITED,
                    run_count=0,
                    created_by=created_by,
                )
                for definition in definitions
            ]
        )

    @staticmethod
    def _lock_definition_workspace(
        workspace_id: uuid.UUID, *, require_running: bool = True
    ) -> Workspace:
        """Fence definition writes against capture using the same lock order."""
        runner_id = Workspace.objects.values_list("runner_id", flat=True).get(
            pk=workspace_id
        )
        lock_runner(runner_id)
        workspace = Workspace.objects.select_for_update().get(pk=workspace_id)
        if workspace.active_operation or workspace.current_task_id:
            raise ConflictError("Workspace lifecycle outcome unresolved")
        if require_running and workspace.status != WorkspaceStatus.RUNNING.value:
            raise WorkspaceStateError("Workspace must be running to start processes")
        return workspace

    @staticmethod
    def create(process: NewProcess) -> WorkspaceProcess:
        """Create a new process record in running state."""
        with transaction.atomic():
            WorkspaceProcessRepository._lock_definition_workspace(process.workspace.id)
            return WorkspaceProcess.objects.create(
                id=process.process_id,
                workspace=process.workspace,
                command=process.command,
                workdir=process.workdir or "/workspace",
                name=process.name or "",
                status=ProcessStatus.RUNNING,
                created_by=process.created_by,
                session_id=process.session_id,
                run_count=process.run_count,
                kind=process.kind or "persistent",
            )

    @staticmethod
    def get_by_id(process_id: uuid.UUID) -> WorkspaceProcess | None:
        """Fetch a process by its ID."""
        return (
            WorkspaceProcess.objects.filter(id=process_id)
            .select_related("workspace", "workspace__runner", "created_by")
            .first()
        )

    @staticmethod
    def get_for_workspace(
        process_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> WorkspaceProcess | None:
        """Fetch a process scoped to a workspace (None when foreign)."""
        return (
            WorkspaceProcess.objects.filter(id=process_id, workspace_id=workspace_id)
            .select_related("workspace", "workspace__runner", "created_by")
            .first()
        )

    @staticmethod
    def get_by_name(
        workspace_id: uuid.UUID,
        name: str,
        *,
        kind: str | None = None,
        session_id: uuid.UUID | None = None,
    ) -> WorkspaceProcess | None:
        """Fetch a process by exact (case-sensitive) name in a workspace.

        Without filters this prefers the persistent row; pass ``kind``
        (plus ``session_id`` for temp rows) to scope the lookup.
        """
        queryset = WorkspaceProcess.objects.filter(
            workspace_id=workspace_id,
            name=name,
        )
        if kind is not None:
            queryset = queryset.filter(kind=kind)
            if kind == "temp":
                queryset = queryset.filter(session_id=session_id)
        else:
            queryset = queryset.filter(kind="persistent")
        return queryset.select_related(
            "workspace", "workspace__runner", "created_by"
        ).first()

    @staticmethod
    def get_temp_by_name(
        workspace_id: uuid.UUID,
        name: str,
        session_id: uuid.UUID,
    ) -> WorkspaceProcess | None:
        """Fetch a temp process by name scoped to one session."""
        return (
            WorkspaceProcess.objects.filter(
                workspace_id=workspace_id,
                name=name,
                kind="temp",
                session_id=session_id,
            )
            .select_related("workspace", "workspace__runner", "created_by")
            .first()
        )

    @staticmethod
    def preview_facts(
        *, key: str | None = None, port: int | None = None
    ) -> PreviewFacts | None:
        """Return the persistent process a preview key or preview port names.

        Every request of a preview reads this, so only what it needs.
        """
        if key is None and port is None:
            return None
        lookup: dict[str, object] = (
            {"preview_key": key} if key is not None else {"preview_port": port}
        )
        row = (
            WorkspaceProcess.objects.filter(kind="persistent", **lookup)
            .values_list(
                "preview_key",
                "preview_port",
                "id",
                "name",
                "workspace_id",
                "workspace__organization_id",
            )
            .first()
        )
        return PreviewFacts(*row) if row else None

    @staticmethod
    def set_preview_key(process_id: uuid.UUID, key: str) -> bool:
        """Give a process without a preview key *key*; False if it had one."""
        return bool(
            WorkspaceProcess.objects.filter(
                id=process_id, preview_key__isnull=True
            ).update(preview_key=key)
        )

    @staticmethod
    def claim_preview_port(process_id: uuid.UUID, ports: range) -> int | None:
        """Give a process the lowest free preview port of *ports*.

        When every port is taken, the port of the persistent process that
        stopped longest ago moves over; None when all of them run. Ports
        outside *ports* (a narrowed range) are released first.
        """
        with transaction.atomic():
            WorkspaceProcess.objects.filter(preview_port__isnull=False).exclude(
                preview_port__gte=ports.start, preview_port__lt=ports.stop
            ).update(preview_port=None)
            taken = set(
                WorkspaceProcess.objects.select_for_update()
                .filter(preview_port__isnull=False)
                .values_list("preview_port", flat=True)
            )
            port = next((port for port in ports if port not in taken), None)
            if port is None:
                stale = (
                    WorkspaceProcess.objects.select_for_update()
                    .filter(preview_port__isnull=False)
                    .exclude(status=ProcessStatus.RUNNING)
                    .exclude(id=process_id)
                    .order_by("updated_at")
                    .first()
                )
                if stale is None:
                    return None
                port = stale.preview_port
                WorkspaceProcess.objects.filter(id=stale.id).update(preview_port=None)
            WorkspaceProcess.objects.filter(id=process_id).update(preview_port=port)
            return port

    @staticmethod
    def update_for_restart(process_id: uuid.UUID, run: ProcessRestart) -> int:
        """Reset a row for a new run on the same process id.

        Keeps ``name`` unchanged; overwrites command/workdir, resets
        lifecycle to RUNNING, clears pid/exit/ended_at, sets log path,
        run count and a fresh started_at (auto_now_add needs explicit set).
        Returns rows updated.
        """
        run_count = run.run_count
        fields: dict[str, object] = {
            "command": run.command,
            "workdir": run.workdir or "/workspace",
            "status": ProcessStatus.RUNNING,
            "pid": None,
            "exit_code": None,
            "ended_at": None,
            "log_path": "",
            "run_count": run_count,
            "started_at": timezone.now(),
        }
        if run.created_by is not None:
            fields["created_by"] = run.created_by
        if run.session_id is not None:
            fields["session_id"] = run.session_id
        with transaction.atomic():
            workspace_id = WorkspaceProcess.objects.values_list(
                "workspace_id", flat=True
            ).get(pk=process_id)
            WorkspaceProcessRepository._lock_definition_workspace(workspace_id)
            process = WorkspaceProcess.objects.select_for_update().get(pk=process_id)
            if (
                process.status == ProcessStatus.RUNNING.value
                or run_count != max(process.run_count or 0, 0) + 1
            ):
                raise ConflictError(
                    "Process changed during start; refresh and try again"
                )
            return WorkspaceProcess.objects.filter(id=process_id).update(**fields)

    @staticmethod
    def list_by_workspace(
        workspace_id: uuid.UUID,
        *,
        kinds: tuple[str, ...] | None = None,
        running_only: bool = False,
    ) -> QuerySet[WorkspaceProcess]:
        """Return processes for a workspace, newest first.

        ``kinds`` restricts to ``persistent``/``temp`` rows; ``running_only``
        keeps only RUNNING rows (the user-visible temp subset).
        """
        queryset = WorkspaceProcess.objects.filter(workspace_id=workspace_id)
        if kinds is not None:
            queryset = queryset.filter(kind__in=list(kinds))
        if running_only:
            queryset = queryset.filter(status=ProcessStatus.RUNNING)
        return queryset.select_related("created_by")

    @staticmethod
    def list_stored(
        workspace_id: uuid.UUID, *, kinds: tuple[str, ...]
    ) -> list[StoredProcess]:
        """Return the stored state of a workspace's processes of *kinds*."""
        rows = WorkspaceProcess.objects.filter(
            workspace_id=workspace_id, kind__in=list(kinds)
        ).values_list(*StoredProcess._fields)
        return [StoredProcess(*row) for row in rows]

    @staticmethod
    def list_running_by_workspace(
        workspace_id: uuid.UUID,
    ) -> QuerySet[WorkspaceProcess]:
        """Return processes still marked running for a workspace."""
        return WorkspaceProcess.objects.filter(
            workspace_id=workspace_id,
            status=ProcessStatus.RUNNING,
        )

    @staticmethod
    def list_running_session_processes(
        workspace_id: uuid.UUID,
        session_id: uuid.UUID,
        *,
        kind: str | None = None,
    ) -> QuerySet[WorkspaceProcess]:
        """Return RUNNING rows of one agent session (cleanup hook source).

        ``kind="temp"`` restricts to session-scoped temp rows; ``None``
        returns all running rows of the session.
        """
        queryset = WorkspaceProcess.objects.filter(
            workspace_id=workspace_id,
            session_id=session_id,
            status=ProcessStatus.RUNNING,
        )
        if kind is not None:
            queryset = queryset.filter(kind=kind)
        return queryset.select_related("workspace", "workspace__runner")

    @staticmethod
    def update_status(
        process_id: uuid.UUID,
        *,
        status: str,
        pid: int | None = None,
        log_path: str | None = None,
    ) -> int:
        """Update the status (and a confirmed pid/log). Returns rows updated."""
        fields: dict[str, object] = {"status": status}
        if pid is not None:
            fields["pid"] = pid
        if log_path is not None:
            fields["log_path"] = log_path
        return WorkspaceProcess.objects.filter(id=process_id).update(**fields)

    @staticmethod
    def mark_finished(
        process_id: uuid.UUID,
        *,
        status: str,
        exit_code: int | None = None,
    ) -> int:
        """Mark a process finished with an end timestamp."""
        return WorkspaceProcess.objects.filter(id=process_id).update(
            status=status,
            exit_code=exit_code,
            ended_at=timezone.now(),
        )

    @staticmethod
    def mark_processes_killed(
        workspace_id: uuid.UUID,
        *,
        status: str,
    ) -> int:
        """Mark all running processes of a workspace killed/finished."""
        return WorkspaceProcess.objects.filter(
            workspace_id=workspace_id,
            status=ProcessStatus.RUNNING,
        ).update(status=status, ended_at=timezone.now())

    @staticmethod
    def delete(process_id: uuid.UUID) -> int:
        """Delete a process record. Returns rows deleted."""
        deleted, _ = WorkspaceProcess.objects.filter(id=process_id).delete()
        return deleted

    @staticmethod
    def delete_for_workspace(
        process_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> int:
        """Delete a process scoped to a workspace. Returns rows deleted."""
        with transaction.atomic():
            WorkspaceProcessRepository._lock_definition_workspace(
                workspace_id, require_running=False
            )
            deleted, _ = WorkspaceProcess.objects.filter(
                id=process_id, workspace_id=workspace_id
            ).delete()
            return deleted
