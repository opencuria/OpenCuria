"""Workspace terminal and desktop sessions: leases, tickets and clipboard."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Body, Router, Status
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.runners.schemas.workspaces import (
    DesktopClipboardReadIn,
    DesktopClipboardReadOut,
    DesktopClipboardWriteIn,
    DesktopRenewOut,
    DesktopStartOut,
    DesktopStatusOut,
    DesktopStopOut,
    DesktopTakeControlOut,
    DesktopTicketOut,
    DesktopViewerIntentIn,
    TerminalStartIn,
    TerminalStartOut,
)
from apps.runners.services.composition import get_runner_service
from apps.runners.services.desktop_tickets import DESKTOP_TICKET_MAX_AGE_SECONDS
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .common import (
    get_owned_workspace_async,
)

interactive_session_router = Router(tags=["workspaces"])


@interactive_session_router.post(
    "/{workspace_id}/terminal/",
    response={202: TerminalStartOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Start interactive terminal",
)
async def start_terminal(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: TerminalStartIn = None,
):
    """Start an interactive PTY terminal in a workspace VM."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)

        cols = payload.cols if payload else 80
        rows = payload.rows if payload else 24
        task = await service.terminal_sessions.start_terminal(
            workspace_id,
            cols=cols,
            rows=rows,
            user_id=request.user.id,
            client_id=payload.client_id if payload else None,
        )
        return Status(202, TerminalStartOut(task_id=task.id))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/",
    response={202: DesktopStartOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Start desktop session",
)
async def start_desktop(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: DesktopViewerIntentIn,
):
    """Start a KasmVNC desktop session in a workspace VM."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        task = await service.desktop_sessions.start_desktop(
            workspace_id,
            user=authenticated_user(request),
            organization_id=org_id,
            viewer_client_id=payload.viewer_client_id,
            intent_revision=payload.intent_revision,
        )
        return Status(202, DesktopStartOut(task_id=task.id))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/ticket/",
    response={200: DesktopTicketOut, 403: ErrorOut, 404: ErrorOut},
    summary="Issue a desktop viewer ticket",
)
async def issue_desktop_ticket(request: HttpRequest, workspace_id: uuid.UUID):
    """Return a short-lived, single-use ticket for the desktop viewer URL."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    try:
        ticket = await get_runner_service().desktop_sessions.issue_desktop_ticket(
            workspace_id,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except NotFoundError as e:
        return error_status(404, e)
    return Status(
        200, DesktopTicketOut(ticket=ticket, expires_in=DESKTOP_TICKET_MAX_AGE_SECONDS)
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
):
    """Release the viewer lease. The display stays up if computer-use holds it."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        task = await service.desktop_sessions.stop_desktop(
            workspace_id,
            user=authenticated_user(request),
            organization_id=org_id,
            viewer_client_id=payload.viewer_client_id,
            intent_revision=payload.intent_revision,
        )
        return Status(202, DesktopStopOut(task_id=task.id))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/renew/",
    response={200: DesktopRenewOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Renew existing viewer intent",
)
async def renew_desktop(
    request: HttpRequest, workspace_id: uuid.UUID, payload: DesktopViewerIntentIn
):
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
        return Status(200, DesktopRenewOut(**result))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@interactive_session_router.post(
    "/{workspace_id}/desktop/take-control/",
    response={200: DesktopTakeControlOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Take desktop control from computer-use",
)
async def take_desktop_control(
    request: HttpRequest,
    workspace_id: uuid.UUID,
):
    """Abort busy computer-use sessions so the viewer can drive the desktop."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        aborted_ids = await service.desktop_sessions.take_desktop_control(
            workspace_id, user=authenticated_user(request), organization_id=org_id
        )
        return Status(200, DesktopTakeControlOut(aborted_session_ids=aborted_ids))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


@interactive_session_router.get(
    "/{workspace_id}/desktop/status/",
    response={200: DesktopStatusOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Get desktop session status",
)
async def desktop_status(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    viewer_client_id: uuid.UUID | None = None,
):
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
        return Status(200, DesktopStatusOut(**result))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)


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
):
    """Write plain text from the browser into the VM desktop clipboard."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await service.desktop_sessions.write_desktop_clipboard(
            workspace_id,
            payload.text,
            user=authenticated_user(request),
            organization_id=org_id,
        )
        text = await service.desktop_sessions.read_desktop_clipboard(
            workspace_id, user=authenticated_user(request), organization_id=org_id
        )
        return Status(200, DesktopClipboardReadOut(text=text))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="validation_error"))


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
    payload: DesktopClipboardReadIn | None = Body(None),
):
    """Read plain text from the VM desktop clipboard for local copy."""
    if not check_api_key_permission(request, APIKeyPermission.TERMINAL_ACCESS):
        return api_key_permission_denied(APIKeyPermission.TERMINAL_ACCESS.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    options = payload or DesktopClipboardReadIn()
    try:
        if options.copy_selection:
            text = await service.desktop_sessions.read_desktop_clipboard(
                workspace_id,
                user=authenticated_user(request),
                organization_id=org_id,
                copy_selection=True,
                shift=options.shift,
            )
        else:
            text = await service.desktop_sessions.read_desktop_clipboard(
                workspace_id, user=authenticated_user(request), organization_id=org_id
            )
        return Status(200, DesktopClipboardReadOut(text=text))
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)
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
