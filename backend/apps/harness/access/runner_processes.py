"""Workspace process control (start, list, stop, restart) for the accessor."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any, Protocol

from typing_extensions import override

from apps.runners.domain.previews import preview_settings, preview_url
from apps.runners.exceptions import RunnerOfflineError, WorkspaceNotFoundError
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.process_manager import ProcessLaunch
from common.exceptions import ConflictError

from .base import RunnerAccessorError, WorkspaceAccessor, sanitize_exec_workdir
from .process_launch import BackgroundProcessLaunch

#: Process-manager failures reported as runner accessor errors.
_PROCESS_ERRORS = (
    RunnerOfflineError,
    ConflictError,
    WorkspaceNotFoundError,
    ValueError,
)


class ProcessControl(Protocol):
    """The process-manager operations the accessor forwards to."""

    async def start_process(
        self, workspace_id: uuid.UUID, launch: ProcessLaunch, /
    ) -> object:
        """Start (or restart by name) a background process."""
        ...

    async def list_processes(
        self, workspace_id: uuid.UUID, /, *, session_id: str | None = None
    ) -> Sequence[object]:
        """List background processes (live-merged)."""
        ...

    async def get_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: str,
        /,
        *,
        session_id: str | None = None,
    ) -> object:
        """Return one background process."""
        ...

    async def stop_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: str,
        /,
        *,
        session_id: str | None = None,
    ) -> object:
        """Stop a background process."""
        ...

    async def restart_process(
        self,
        workspace_id: uuid.UUID,
        id_or_name: str,
        /,
        *,
        session_id: str | None = None,
    ) -> object:
        """Restart a background process on the same row."""
        ...

    async def delete_process(
        self, workspace_id: uuid.UUID, id_or_name: str, /
    ) -> uuid.UUID:
        """Delete a background process (stops it first)."""
        ...


class ProcessHost(Protocol):
    """Owner of the process manager (the runners ``RunnerService``)."""

    @property
    def process_manager(self) -> ProcessControl:
        """The workspace process manager."""
        ...


def _process_key(process_id: str) -> str:
    """Return the stripped process UUID or name (never empty)."""
    key = (process_id or "").strip()
    if not key:
        raise ValueError("process_id must not be empty")
    return key


def _serialize_process(process: object) -> dict[str, Any]:
    """Convert a ``WorkspaceProcess`` ORM row to a JSON-safe dict."""
    ended_at = getattr(process, "ended_at", None)
    started_at = getattr(process, "started_at", None)
    updated_at = getattr(process, "updated_at", None)
    run_count = getattr(process, "run_count", None)
    session_id = getattr(process, "session_id", None)
    return {
        "process_id": str(getattr(process, "id", "")),
        "workspace_id": str(getattr(process, "workspace_id", "")),
        "name": getattr(process, "name", "") or "",
        "command": getattr(process, "command", "") or "",
        "workdir": getattr(process, "workdir", "") or "",
        "pid": getattr(process, "pid", None),
        "log_path": getattr(process, "log_path", "") or "",
        "status": str(getattr(process, "status", "") or ""),
        "exit_code": getattr(process, "exit_code", None),
        "run_count": int(run_count) if run_count is not None else None,
        "kind": str(getattr(process, "kind", "") or "persistent"),
        "preview_url": preview_url(
            preview_settings(),
            getattr(process, "preview_key", None),
            getattr(process, "preview_port", None),
        ),
        "session_id": str(session_id) if session_id else None,
        "started_at": started_at.isoformat() if started_at else None,
        "ended_at": ended_at.isoformat() if ended_at else None,
        "updated_at": updated_at.isoformat() if updated_at else None,
    }


class RunnerProcessControl(WorkspaceAccessor):
    """Named workspace processes managed by the runners process manager."""

    def _runner_service(self) -> ProcessHost:
        """Return the process-wide RunnerService."""
        return get_runner_service()

    def _workspace_uuid(self) -> uuid.UUID:
        """Parse this accessor's workspace id into a UUID."""
        try:
            return uuid.UUID(str(self.workspace_id))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"Invalid workspace_id: {self.workspace_id}") from exc

    @override
    async def process_start(self, launch: BackgroundProcessLaunch) -> dict[str, Any]:
        """Start a detached background process via RunnerService.

        ``kind="temp"`` starts a session-scoped row that the harness
        cleanup hook stops when the owning run finishes (requires
        ``session_id``); otherwise a workspace-global persistent row.
        """
        if not (launch.command or "").strip():
            raise ValueError("command must not be empty")
        safe_workdir = sanitize_exec_workdir(launch.workdir or "/workspace", self.guest)
        service = self._runner_service()
        try:
            process = await service.process_manager.start_process(
                self._workspace_uuid(),
                ProcessLaunch(
                    command=launch.command.strip(),
                    name=launch.name or "",
                    workdir=safe_workdir,
                    env=dict(launch.env or {}),
                    kind=launch.kind,
                    session_id=launch.session_id,
                ),
            )
        except _PROCESS_ERRORS as exc:
            raise RunnerAccessorError(f"process_start failed: {exc}") from exc
        return _serialize_process(process)

    @override
    async def process_list(
        self, *, session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """List background processes via RunnerService (live-merged).

        ``session_id`` scopes temp rows to the owning agent session —
        an agent only sees its own temps plus all persistent rows.
        """
        service = self._runner_service()
        try:
            processes = await service.process_manager.list_processes(
                self._workspace_uuid(), session_id=session_id
            )
        except _PROCESS_ERRORS as exc:
            raise RunnerAccessorError(f"process_list failed: {exc}") from exc
        return [_serialize_process(process) for process in processes]

    @override
    async def process_get(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Return one background process via RunnerService (UUID or name).

        Temp rows only resolve within their owning session.
        """
        key = _process_key(process_id)
        service = self._runner_service()
        try:
            process = await service.process_manager.get_process(
                self._workspace_uuid(), key, session_id=session_id
            )
        except _PROCESS_ERRORS as exc:
            raise RunnerAccessorError(f"process_get failed: {exc}") from exc
        return _serialize_process(process)

    @override
    async def process_stop(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Stop a background process via RunnerService (UUID or name).

        Temp rows only resolve within their owning session.
        """
        key = _process_key(process_id)
        service = self._runner_service()
        try:
            process = await service.process_manager.stop_process(
                self._workspace_uuid(), key, session_id=session_id
            )
        except _PROCESS_ERRORS as exc:
            raise RunnerAccessorError(f"process_stop failed: {exc}") from exc
        return _serialize_process(process)

    @override
    async def process_restart(
        self, process_id: str, *, session_id: str | None = None
    ) -> dict[str, Any]:
        """Restart a background process via RunnerService (UUID or name).

        Temp rows only restart from within their owning session.
        """
        key = _process_key(process_id)
        service = self._runner_service()
        try:
            process = await service.process_manager.restart_process(
                self._workspace_uuid(), key, session_id=session_id
            )
        except _PROCESS_ERRORS as exc:
            raise RunnerAccessorError(f"process_restart failed: {exc}") from exc
        return _serialize_process(process)

    @override
    async def process_delete(self, process_id: str) -> dict[str, Any]:
        """Delete a background process via RunnerService (UUID or name)."""
        key = _process_key(process_id)
        service = self._runner_service()
        try:
            deleted_id = await service.process_manager.delete_process(
                self._workspace_uuid(), key
            )
        except _PROCESS_ERRORS as exc:
            raise RunnerAccessorError(f"process_delete failed: {exc}") from exc
        return {"process_id": str(deleted_id), "deleted": True}
