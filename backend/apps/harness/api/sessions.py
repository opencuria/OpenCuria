"""REST endpoints for harness sessions: create, prompt, steer, fork, edit and stop."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.presenters import session_to_out, session_to_out_with_unread
from apps.harness.schemas import (
    HarnessForkIn,
    HarnessMessageEditIn,
    HarnessMessageIn,
    HarnessModeIn,
    HarnessSessionCreateIn,
    HarnessSessionOut,
    HarnessSessionPatchIn,
    HarnessSteerIn,
    HarnessSteerOut,
)
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.settings import SessionSettingsService
from apps.organizations.services import OrganizationService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id

from . import common

session_router = Router(tags=["harness"])


def _steer_to_out(entry) -> HarnessSteerOut:  # type: ignore[no-untyped-def]
    """Map a :class:`SteerEntry` to its response schema."""
    return HarnessSteerOut(
        id=uuid.UUID(entry.id), content=entry.content, created_at=entry.created_at
    )


@session_router.get(
    "/workspaces/{workspace_id}/harness/sessions/",
    response={200: list[HarnessSessionOut], 403: dict, 404: dict},
    summary="List harness sessions for a workspace",
)
def list_harness_sessions(request: HttpRequest, workspace_id: uuid.UUID):
    """Return all harness sessions of a workspace (owner-scoped)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    try:
        common.owned_workspace(request, org_id, workspace_id)
        conversations = ConversationService()
        sessions = conversations.list_sessions(workspace_id)
        unread_map = conversations.unread_for_sessions(sessions)
        attention_map = conversations.attention_for_sessions(sessions)
        return Status(
            200,
            [
                session_to_out(
                    session,
                    unread=unread_map.get(session.id, False),
                    manual_unread=session.manual_unread_at is not None,
                    needs_attention=attention_map.get(session.id, {}).get(
                        "needs_attention", False
                    ),
                    attention_kind=attention_map.get(session.id, {}).get(
                        "attention_kind", ""
                    ),
                )
                for session in sessions
            ],
        )
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@session_router.post(
    "/workspaces/{workspace_id}/harness/sessions/",
    response={
        201: HarnessSessionOut,
        400: dict,
        403: dict,
        404: dict,
        409: dict,
    },
    summary="Create a harness session and start the first run",
)
async def create_harness_session(
    request: HttpRequest, workspace_id: uuid.UUID, payload: HarnessSessionCreateIn
):
    """Create a session and dispatch the first prompt as a background run."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    try:
        workspace = await sync_to_async(common.owned_workspace)(
            request, org_id, workspace_id
        )
        service = common.resolve_harness_service()
        session = await sync_to_async(service.create_session)(
            workspace_id=workspace.id,
            organization_id=org_id,
            prompt=payload.prompt,
            agent_name=payload.agent_name or "build",
            harness_id=payload.harness_id,
            connection_id=payload.connection_id,
            mode=payload.mode or "build",
            model=payload.model or "",
            reasoning_effort=payload.reasoning_effort or "",
            skill_ids=payload.skill_ids or [],
            user_id=request.user.id,
        )
        try:
            await service.start_run(
                session,
                payload.prompt,
                organization_id=org_id,
                workspace_id=str(workspace.id),
                user_id=request.user.id,
                skill_ids=payload.skill_ids or [],
            )
        except Exception:
            # No empty chat stays behind when the first run is refused.
            await ConversationService().discard_empty_chat(session)
            raise
        fresh = await sync_to_async(ConversationService().get_session)(session.id)
        return Status(
            201,
            await sync_to_async(session_to_out_with_unread)(
                ConversationService(), fresh
            ),
        )
    except AuthenticationError as exc:
        status = 403 if exc.code == "authentication_error" else 401
        return Status(status, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.post(
    "/harness/sessions/{session_id}/message",
    response={
        202: HarnessSessionOut,
        400: dict,
        401: dict,
        403: dict,
        404: dict,
        409: dict,
    },
    summary="Send a follow-up prompt to a harness session",
)
async def send_harness_message(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessMessageIn
):
    """Start a follow-up run on an idle session (409 when busy)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        try:
            SessionAccessService.require_external_owner(
                engine_id=getattr(session, "harness_id", "native"),
                owner_id=getattr(session, "created_by_id", None),
                user_id=request.user.id,
            )
        except AuthenticationError as exc:
            return Status(403, {"detail": exc.message, "code": "permission_denied"})
        SessionAccessService.require_user_promptable(session.parent_id)
        if not await sync_to_async(service.is_running)(session.id):
            settings = SessionSettingsService()
            if payload.mode and payload.mode.strip():
                session = await sync_to_async(settings.set_mode)(
                    session.id, payload.mode
                )
            if payload.model and payload.model.strip():
                session = await sync_to_async(settings.set_model)(
                    session.id, payload.model
                )
            if payload.reasoning_effort and payload.reasoning_effort.strip():
                session = await sync_to_async(settings.set_reasoning_effort)(
                    session.id, payload.reasoning_effort
                )
        await service.start_run(
            session,
            payload.prompt,
            organization_id=org_id,
            workspace_id=str(session.workspace_id),
            user_id=request.user.id,
            skill_ids=payload.skill_ids if payload.skill_ids else None,
        )
        fresh = await sync_to_async(ConversationService().get_session)(session.id)
        return Status(
            202,
            await sync_to_async(session_to_out_with_unread)(
                ConversationService(), fresh
            ),
        )
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.post(
    "/harness/sessions/{session_id}/steer",
    response={202: HarnessSteerOut, 400: dict, 403: dict, 404: dict, 409: dict},
    summary="Send a message into the running turn of a harness session",
)
async def steer_harness_session(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessSteerIn
):
    """Queue a message the active run picks up at its next step boundary.

    Answers 409 ``no_active_run`` when the run already ended; clients then
    send the message as a regular prompt. A message still queued when the
    run settles automatically starts a follow-up run.
    """
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    await sync_to_async(OrganizationService().require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        SessionAccessService.require_external_owner(
            engine_id=getattr(session, "harness_id", "native"),
            owner_id=getattr(session, "created_by_id", None),
            user_id=request.user.id,
        )
        entry = await service.steer_run(
            session, payload.prompt, user_id=request.user.id
        )
        return Status(202, _steer_to_out(entry))
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.delete(
    "/harness/sessions/{session_id}/steer/{steer_id}",
    response={200: HarnessSteerOut, 403: dict, 404: dict},
    summary="Withdraw a queued message before the running turn picked it up",
)
async def withdraw_harness_steer(
    request: HttpRequest, session_id: uuid.UUID, steer_id: uuid.UUID
):
    """Remove a queued message; 404 ``not_found`` once the run consumed it."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    await sync_to_async(OrganizationService().require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        SessionAccessService.require_external_owner(
            engine_id=getattr(session, "harness_id", "native"),
            owner_id=getattr(session, "created_by_id", None),
            user_id=request.user.id,
        )
        entry = await service.withdraw_steer(session, str(steer_id))
        return Status(200, _steer_to_out(entry))
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@session_router.post(
    "/harness/sessions/{session_id}/fork",
    response={201: HarnessSessionOut, 400: dict, 403: dict, 404: dict},
    summary="Fork a harness session (read-only, works while busy)",
)
async def fork_harness_session(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessForkIn
):
    """Fork a session through the selected assistant answer."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        service = ConversationService()
        session = await sync_to_async(service.get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        forked = await service.fork_session(session.id, payload.message_id)
        out = await sync_to_async(session_to_out_with_unread)(service, forked)
        return Status(201, out)
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.post(
    "/harness/sessions/{session_id}/messages/{message_id}/edit",
    response={
        202: HarnessSessionOut,
        400: dict,
        401: dict,
        403: dict,
        404: dict,
        409: dict,
    },
    summary="Edit a user message and rerun the session from there",
)
async def edit_harness_message(
    request: HttpRequest,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: HarnessMessageEditIn,
):
    """Edit a user message, drop the suffix, and start a rerun (409 busy)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        try:
            SessionAccessService.require_external_owner(
                engine_id=getattr(session, "harness_id", "native"),
                owner_id=getattr(session, "created_by_id", None),
                user_id=request.user.id,
            )
        except AuthenticationError as exc:
            return Status(403, {"detail": exc.message, "code": "permission_denied"})
        await service.edit_user_message(
            session.id,
            message_id=message_id,
            prompt=payload.prompt,
            mode=common.non_empty(payload.mode),
            model=common.non_empty(payload.model),
            reasoning_effort=common.non_empty(payload.reasoning_effort),
            skill_ids=payload.skill_ids if payload.skill_ids else None,
            organization_id=org_id,
            workspace_id=str(session.workspace_id),
            user_id=request.user.id,
        )
        fresh = await sync_to_async(ConversationService().get_session)(session.id)
        return Status(
            202,
            await sync_to_async(session_to_out_with_unread)(
                ConversationService(), fresh
            ),
        )
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.patch(
    "/harness/sessions/{session_id}",
    response={200: HarnessSessionOut, 400: dict, 403: dict, 404: dict},
    summary="Update a harness session (title)",
)
async def patch_harness_session(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessSessionPatchIn
):
    """Rename a harness session (owner-scoped)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        if not (payload.title or "").strip():
            raise ValueError("title must not be empty")
        updated = await sync_to_async(SessionSettingsService().update_title)(
            session.id, payload.title
        )
        return Status(
            200,
            await sync_to_async(session_to_out_with_unread)(
                ConversationService(), updated
            ),
        )
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.delete(
    "/harness/sessions/{session_id}",
    response={204: None, 403: dict, 404: dict, 409: dict},
    summary="Delete a harness session",
)
async def delete_harness_session(request: HttpRequest, session_id: uuid.UUID):
    """Delete a session, aborting any active run first (owner-scoped)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        await service.delete_session(session.id)
        return Status(204, None)
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})


@session_router.patch(
    "/harness/sessions/{session_id}/mode",
    response={200: HarnessSessionOut, 400: dict, 403: dict, 404: dict, 409: dict},
    summary="Switch a harness session's plan|build mode (idle only)",
)
async def set_harness_session_mode(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessModeIn
):
    """Switch mode on an idle session (409 when a run is active)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        if await sync_to_async(service.is_running)(session.id):
            raise ConflictError(
                f"Harness session '{session.id}' already has an active run"
            )
        updated = await sync_to_async(SessionSettingsService().set_mode)(
            session.id, payload.mode
        )
        return Status(
            200,
            await sync_to_async(session_to_out_with_unread)(
                ConversationService(), updated
            ),
        )
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@session_router.post(
    "/harness/sessions/{session_id}/abort",
    response={200: HarnessSessionOut, 403: dict, 404: dict, 409: dict},
    summary="Abort the active run of a harness session",
)
async def abort_harness_session(request: HttpRequest, session_id: uuid.UUID):
    """Cancel the active run task and mark message/parts aborted."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    org_service = OrganizationService()
    await sync_to_async(org_service.require_membership)(request.user, org_id)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(ConversationService().get_session)(session_id)
        await sync_to_async(common.owned_workspace)(
            request, org_id, session.workspace_id
        )
        aborted = await service.abort_run(session.id)
        return Status(
            200,
            await sync_to_async(session_to_out_with_unread)(
                ConversationService(), aborted
            ),
        )
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
