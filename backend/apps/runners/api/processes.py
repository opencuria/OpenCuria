"""Workspace background processes (workspace-bound, no auto-restart)."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.runners.enums import ProcessKind, ProcessStatus
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.schemas.workspaces import ProcessOut
from apps.runners.services.composition import get_runner_service
from apps.runners.services.process_controls import (
    ProcessControlService,
    TemporaryProcessControlError,
)
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .common import Answer, service_error, validation_error

process_router = Router(tags=["workspaces"])


def _process_to_out(process: WorkspaceProcess, *, detailed: bool = True) -> ProcessOut:
    """Map a WorkspaceProcess ORM instance to ProcessOut.

    Without *detailed*, the command, working directory, pid and log stay
    hidden (members who may only open previews).
    """
    return ProcessOut(
        id=process.id,
        workspace_id=process.workspace_id,
        name=process.name,
        command=process.command if detailed else "",
        workdir=process.workdir if detailed else "",
        pid=process.pid if detailed else None,
        log_path=process.log_path if detailed else "",
        status=ProcessStatus(process.status),
        exit_code=process.exit_code,
        run_count=process.run_count,
        kind=ProcessKind(process.kind or ProcessKind.PERSISTENT),
        preview_url=get_runner_service().previews.url(process),
        started_at=process.started_at,
        ended_at=process.ended_at,
        updated_at=process.updated_at,
    )


@process_router.get(
    "/{workspace_id}/processes/",
    response={200: list[ProcessOut], 403: ErrorOut, 404: ErrorOut},
    summary="List background processes",
)
async def list_processes(
    request: HttpRequest, workspace_id: uuid.UUID, *, live: bool = False
) -> Answer[list[ProcessOut]]:
    """List background processes, using heartbeat-reconciled DB state by default.

    The runner heartbeat updates process state every 15 seconds, so a normal
    listing may reflect state up to one heartbeat interval ago. Pass
    ``?live=true`` to force a runner reconciliation (for explicit refreshes).
    Users see all persistent processes plus running temp processes; finished
    temps stay in the DB but are hidden here. Members a workspace is shared
    with for previews only see the processes with a preview, without their
    commands, pids and logs.
    """
    if not check_api_key_permission(
        request, APIKeyPermission.WORKSPACES_PROCESSES_READ
    ):
        return api_key_permission_denied(
            APIKeyPermission.WORKSPACES_PROCESSES_READ.value
        )
    org_id = get_organization_id(request)
    service = ProcessControlService(get_runner_service())
    try:
        listing = await service.list_processes(
            workspace_id,
            user=authenticated_user(request),
            organization_id=org_id,
            live=live,
        )
        return Status(
            200,
            [
                _process_to_out(process, detailed=listing.detailed)
                for process in listing.processes
            ],
        )
    except NotFoundError as e:
        return error_status(404, e)


@process_router.post(
    "/{workspace_id}/processes/{process_id}/stop/",
    response={200: ProcessOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Stop a background process",
)
async def stop_process(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    process_id: str,
) -> Answer[ProcessOut]:
    """Stop a background process (SIGTERM, then SIGKILL after grace).

    ``process_id`` accepts a process UUID or the exact process name.
    Stopping is the only user action allowed on running temp processes;
    a stopped temp vanishes from the user list (its DB row is kept).
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_PROCESSES_RUN):
        return api_key_permission_denied(
            APIKeyPermission.WORKSPACES_PROCESSES_RUN.value
        )
    org_id = get_organization_id(request)
    service = ProcessControlService(get_runner_service())
    try:
        process = await service.stop_process(
            workspace_id,
            process_id,
            user=authenticated_user(request),
            organization_id=org_id,
        )
        return Status(200, _process_to_out(process))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@process_router.post(
    "/{workspace_id}/processes/{process_id}/restart/",
    response={
        200: ProcessOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Restart (same row, new log)",
)
async def restart_process(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    process_id: str,
) -> Answer[ProcessOut]:
    """Restart a background process on the same row (stable id, new log).

    Reuses the stored command/workdir; ``process_id`` accepts a process
    UUID or the exact process name. No request body required.
    Temporary processes cannot be restarted by users (400) — they live
    only for their agent session.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_PROCESSES_RUN):
        return api_key_permission_denied(
            APIKeyPermission.WORKSPACES_PROCESSES_RUN.value
        )
    org_id = get_organization_id(request)
    service = ProcessControlService(get_runner_service())
    try:
        process = await service.restart_process(
            workspace_id,
            process_id,
            user=authenticated_user(request),
            organization_id=org_id,
        )
        return Status(200, _process_to_out(process))
    except TemporaryProcessControlError as e:
        return error_status(400, e)
    except (NotFoundError, ConflictError) as e:
        return service_error(e)
    except ValueError as e:
        return validation_error(e)


@process_router.delete(
    "/{workspace_id}/processes/{process_id}/",
    response={204: None, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Delete a background process",
)
async def delete_process(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    process_id: str,
) -> Answer[None]:
    """Delete a background process row (stops it first if running).

    ``process_id`` accepts a process UUID or the exact process name.
    Temporary processes cannot be deleted by users (400) — stop them
    instead; finished temps vanish from the user list while their DB
    rows are kept.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_PROCESSES_RUN):
        return api_key_permission_denied(
            APIKeyPermission.WORKSPACES_PROCESSES_RUN.value
        )
    org_id = get_organization_id(request)
    service = ProcessControlService(get_runner_service())
    try:
        await service.delete_process(
            workspace_id,
            process_id,
            user=authenticated_user(request),
            organization_id=org_id,
        )
        return Status(204, None)
    except TemporaryProcessControlError as e:
        return error_status(400, e)
    except (NotFoundError, ConflictError) as e:
        return service_error(e)
