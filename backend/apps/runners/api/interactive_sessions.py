"""Workspace terminal and desktop sessions: leases, tickets and clipboard."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable
from typing import Protocol

from django.http import HttpRequest
from ninja import Body, Router, Status
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.accounts.api_auth import (
    authenticated_user,
    check_api_key_permission,
    entry_grant,
)
from apps.accounts.models import APIKeyPermission, User
from apps.runners.models.workspaces import Task
from apps.runners.schemas.workspaces import (
    DesktopClipboardReadIn,
    DesktopClipboardReadOut,
    DesktopClipboardWriteIn,
    DesktopControlOut,
    DesktopRenewOut,
    DesktopStartOut,
    DesktopStatusOut,
    DesktopStopOut,
    DesktopTicketOut,
    DesktopViewerIn,
    DesktopViewerIntentIn,
    TerminalStartIn,
    TerminalStartOut,
)
from apps.runners.services.composition import get_runner_service
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut
from common.tickets import DESKTOP_TICKETS
from common.workspace_sharing import WorkspaceAccess

from .common import (
    Answer,
    get_workspace_with_async,
    service_error,
    validation_error,
)

interactive_session_router = Router(tags=["workspaces"])


class ViewerStep(Protocol):
    """A desktop viewer lease step (start or stop) for one browser tab."""

    def __call__(
        self,
        workspace_id: uuid.UUID,
        *,
        user: User,
        organization_id: uuid.UUID,
        viewer_client_id: uuid.UUID,
        intent_revision: int,
    ) -> Awaitable[Task]:
        """Dispatch the step and return its task."""
        ...


async def _viewer_step(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: DesktopViewerIntentIn,
    step: ViewerStep,
) -> Task:
    """Run a viewer lease step for the caller's tab and return its task."""
    return await step(
        workspace_id,
        user=authenticated_user(request),
        organization_id=get_organization_id(request),
        viewer_client_id=payload.viewer_client_id,
        intent_revision=payload.intent_revision,
    )


@interactive_session_router.post(
    "/{workspace_id}/terminal/",
    response={202: TerminalStartOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Start interactive terminal",
)
async def start_terminal(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: TerminalStartIn | None = None,
) -> Answer[TerminalStartOut]:
    """Start an interactive PTY terminal in a workspace VM.

    It belongs to the user: ``terminal:started`` names it, and any connection of
    the user goes on with it after ``frontend:terminal_attach``. Without a
    connection it ends after 15 minutes.
    """
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    size = payload or TerminalStartIn()
    try:
        await get_workspace_with_async(
            request, org_id, workspace_id, WorkspaceAccess.USE
        )
        task = await get_runner_service().terminal_sessions.start_terminal(
            workspace_id,
            cols=size.cols,
            rows=size.rows,
            user_id=authenticated_user(request).id,
            client_id=payload.client_id if payload else None,
        )
        return Status(202, TerminalStartOut(task_id=task.id))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/",
    response={202: DesktopStartOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Start desktop session",
)
async def start_desktop(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: DesktopViewerIntentIn,
) -> Answer[DesktopStartOut]:
    """Start a KasmVNC desktop session in a workspace VM."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    sessions = get_runner_service().desktop_sessions
    try:
        task = await _viewer_step(
            request, workspace_id, payload, sessions.start_desktop
        )
        return Status(202, DesktopStartOut(task_id=task.id))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/ticket/",
    response={200: DesktopTicketOut, 403: ErrorOut, 404: ErrorOut},
    summary="Issue a desktop viewer ticket",
)
async def issue_desktop_ticket(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[DesktopTicketOut]:
    """Return a short-lived, single-use ticket for the desktop viewer URL."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    try:
        ticket = await get_runner_service().desktop_sessions.issue_desktop_ticket(
            workspace_id,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
            session=entry_grant(request).session,
        )
    except NotFoundError as e:
        return error_status(404, e)
    return Status(
        200, DesktopTicketOut(ticket=ticket, expires_in=DESKTOP_TICKETS.ticket_max_age)
    )


@interactive_session_router.post(
    "/{workspace_id}/desktop/stop/",
    response={202: DesktopStopOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Stop desktop session",
)
async def stop_desktop(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: DesktopViewerIntentIn,
) -> Answer[DesktopStopOut]:
    """Release the viewer lease. The display stays up if computer-use holds it."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    sessions = get_runner_service().desktop_sessions
    try:
        task = await _viewer_step(request, workspace_id, payload, sessions.stop_desktop)
        return Status(202, DesktopStopOut(task_id=task.id))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/renew/",
    response={200: DesktopRenewOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Renew existing viewer intent",
)
async def renew_desktop(
    request: HttpRequest, workspace_id: uuid.UUID, payload: DesktopViewerIntentIn
) -> Answer[DesktopRenewOut]:
    """Renew only the authenticated tab's existing held lease."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    try:
        result = await get_runner_service().desktop_sessions.renew_desktop(
            workspace_id,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
            viewer_client_id=payload.viewer_client_id,
            intent_revision=payload.intent_revision,
        )
        return Status(200, DesktopRenewOut.model_validate(result))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


async def _set_control(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: DesktopViewerIn,
    *,
    take: bool,
) -> Answer[DesktopControlOut]:
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    try:
        control = await get_runner_service().desktop_sessions.set_desktop_control(
            workspace_id,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
            viewer_client_id=payload.viewer_client_id,
            take=take,
        )
        return Status(200, DesktopControlOut.model_validate(control))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/take-control/",
    response={200: DesktopControlOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Take control of the desktop",
)
async def take_desktop_control(
    request: HttpRequest, workspace_id: uuid.UUID, payload: DesktopViewerIn
) -> Answer[DesktopControlOut]:
    """Give the viewer's user the desktop input; running agents wait, never stop."""
    return await _set_control(request, workspace_id, payload, take=True)


@interactive_session_router.post(
    "/{workspace_id}/desktop/release-control/",
    response={200: DesktopControlOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Give desktop control back",
)
async def release_desktop_control(
    request: HttpRequest, workspace_id: uuid.UUID, payload: DesktopViewerIn
) -> Answer[DesktopControlOut]:
    """Give the desktop input back to agents (closing the viewer does too)."""
    return await _set_control(request, workspace_id, payload, take=False)


@interactive_session_router.get(
    "/{workspace_id}/desktop/status/",
    response={200: DesktopStatusOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Get desktop session status",
)
async def desktop_status(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    viewer_client_id: uuid.UUID | None = None,
) -> Answer[DesktopStatusOut]:
    """Check whether a desktop session is active for the workspace."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        result = await service.desktop_sessions.viewer_desktop_status(
            workspace_id,
            user=authenticated_user(request),
            organization_id=org_id,
            viewer_client_id=viewer_client_id,
        )
        return Status(200, DesktopStatusOut.model_validate(result))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/clipboard/write/",
    response={
        200: DesktopClipboardReadOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Write text into desktop clipboard",
)
async def desktop_clipboard_write(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: DesktopClipboardWriteIn,
) -> Answer[DesktopClipboardReadOut]:
    """Write plain text from the browser into the VM desktop clipboard."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    sessions = get_runner_service().desktop_sessions
    user = authenticated_user(request)
    try:
        await sessions.write_desktop_clipboard(
            workspace_id, payload.text, user=user, organization_id=org_id
        )
        text = await sessions.read_desktop_clipboard(
            workspace_id, user=user, organization_id=org_id
        )
        return Status(200, DesktopClipboardReadOut(text=text))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)
    except ValueError as e:
        return validation_error(e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/clipboard/read/",
    response={
        200: DesktopClipboardReadOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Read text from desktop clipboard",
)
async def desktop_clipboard_read(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: Body[DesktopClipboardReadIn | None] = None,
) -> Answer[DesktopClipboardReadOut]:
    """Read plain text from the VM desktop clipboard for local copy."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    options = payload or DesktopClipboardReadIn()
    try:
        text = await get_runner_service().desktop_sessions.read_desktop_clipboard(
            workspace_id,
            user=authenticated_user(request),
            organization_id=org_id,
            copy_selection=options.copy_selection,
            shift=options.shift if options.copy_selection else False,
        )
        return Status(200, DesktopClipboardReadOut(text=text))
    except (NotFoundError, ConflictError) as e:
        return service_error(e)
    except (RuntimeError, TimeoutError, SocketIOTimeoutError):
        if not options.copy_selection:
            raise
        return Status(
            409,
            ErrorOut(
                detail="Unable to copy the desktop selection. Try again.",
                code="conflict",
            ),
        )
