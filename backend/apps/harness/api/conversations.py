"""REST endpoints for saved conversations: feeds, timelines, todos and gates."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.http import HttpRequest
from ninja import Query, Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.presenters import (
    TimelineBounds,
    TimelineSources,
    part_to_out,
    timeline_to_out,
)
from apps.harness.schemas import (
    HarnessConversationOut,
    HarnessPermissionOut,
    HarnessPermissionResolveIn,
    HarnessQuestionOut,
    HarnessQuestionResolveIn,
    HarnessTodoOut,
    TimelineWindowIn,
)
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.organizations.services import OrganizationService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError
from common.request_context import get_organization_id

from . import common

conversation_router = Router(tags=["harness"])


@conversation_router.get(
    "/harness/conversations/",
    response={200: list[HarnessConversationOut], 403: dict},
    summary="List harness conversations across owned workspaces",
)
def list_harness_conversations(request: HttpRequest):
    """Return root sessions across the caller's workspaces in the org."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    runner_service = common.runner_service()
    workspaces = runner_service.runner_lifecycle.list_workspaces(
        organization_id=org_id,
        user=request.user,
    )
    service = ConversationService()
    workspace_ids = [workspace.id for workspace in workspaces]
    rows = service.list_conversations(workspace_ids=workspace_ids)
    return Status(
        200,
        [
            HarnessConversationOut(
                session_id=uuid.UUID(row["session_id"]),
                workspace_id=uuid.UUID(row["workspace_id"]),
                workspace_name=row["workspace_name"],
                title=row["title"],
                status=row["status"],
                mode=row["mode"],
                agent_name=row["agent_name"],
                harness_id=row["harness_id"],
                model=row.get("model") or "",
                reasoning_effort=row.get("reasoning_effort") or "",
                unread=row["unread"],
                manual_unread=bool(row.get("manual_unread")),
                needs_attention=bool(row.get("needs_attention")),
                attention_kind=row.get("attention_kind") or "",
                updated_at=datetime.fromisoformat(row["updated_at"]),
                last_message_at=datetime.fromisoformat(row["last_message_at"]),
            )
            for row in rows
        ],
    )


@conversation_router.post(
    "/harness/sessions/{session_id}/read",
    response={204: None, 403: dict, 404: dict},
    summary="Mark a harness session as read",
)
def mark_harness_session_read(request: HttpRequest, session_id: uuid.UUID):
    """Record that the user opened a harness session (dashboard unread)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    try:
        service = ConversationService()
        session = service.get_session(session_id)
        common.owned_workspace(request, org_id, session.workspace_id)
        service.mark_session_read(session.id)
        return Status(204, None)
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@conversation_router.post(
    "/harness/sessions/{session_id}/unread",
    response={204: None, 403: dict, 404: dict},
    summary="Mark a harness session as unread",
)
def mark_harness_session_unread(request: HttpRequest, session_id: uuid.UUID):
    """Record that the user explicitly marked a harness session unread."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    try:
        service = ConversationService()
        session = service.get_session(session_id)
        common.owned_workspace(request, org_id, session.workspace_id)
        service.mark_session_unread(session.id)
        return Status(204, None)
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@conversation_router.post(
    "/harness/sessions/{session_id}/messages/{message_id}/notice-dismiss",
    response={204: None, 403: dict, 404: dict},
    summary="Dismiss the stopped/failed notice of a harness message",
)
def dismiss_harness_notice(
    request: HttpRequest, session_id: uuid.UUID, message_id: uuid.UUID
):
    """Persist that the user dismissed one stopped/failed notice."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    try:
        service = ConversationService()
        session = service.get_session(session_id)
        common.owned_workspace(request, org_id, session.workspace_id)
        service.dismiss_notice(session.id, message_id)
        return Status(204, None)
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@conversation_router.get(
    "/harness/sessions/{session_id}/timeline",
    response={200: dict, 403: dict, 404: dict},
    summary="Load session messages with lightweight part projections",
)
def get_harness_timeline(
    request: HttpRequest,
    session_id: uuid.UUID,
    window: TimelineWindowIn = Query(...),
):
    """Return the session envelope without heavyweight detail fields.

    All messages by default. ``limit`` keeps the newest ones of the range
    from ``since`` (inclusive) up to ``before`` (exclusive), both message
    positions; ``older_count`` is how many messages precede the returned ones.
    """
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    try:
        conversations = ConversationService()
        session = conversations.get_session(session_id)
        common.owned_workspace(request, org_id, session.workspace_id)
        service = common.resolve_harness_service()
        return Status(
            200,
            timeline_to_out(
                conversations,
                session,
                TimelineSources(
                    interactions=service.interactions,
                    pending_steers=service.list_pending_steers,
                    scheduled_messages=common.scheduled_message_service().snapshot,
                ),
                TimelineBounds(
                    limit=window.limit, before=window.before, since=window.since
                ),
            ),
        )
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@conversation_router.get(
    "/harness/sessions/{session_id}/parts/{part_id}",
    response={200: dict, 403: dict, 404: dict},
    summary="Load one full harness part by ID",
)
def get_harness_part(request: HttpRequest, session_id: uuid.UUID, part_id: uuid.UUID):
    """Return full detail for one part in an owned session."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    try:
        service = ConversationService()
        session = service.get_session(session_id)
        common.owned_workspace(request, org_id, session.workspace_id)
        part = service.get_part(session.id, part_id)
        return Status(200, part_to_out(part))
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@conversation_router.get(
    "/harness/sessions/{session_id}/todos",
    response={200: list[HarnessTodoOut], 403: dict, 404: dict},
    summary="List todos of a harness session",
)
def list_harness_todos(request: HttpRequest, session_id: uuid.UUID):
    """Return persisted todos of a session (owner-scoped)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    try:
        service = ConversationService()
        session = service.get_session(session_id)
        common.owned_workspace(request, org_id, session.workspace_id)
        rows = service.list_todos(session.id)
        return Status(
            200,
            [
                HarnessTodoOut(
                    id=row["id"],
                    content=row["content"],
                    status=row["status"],
                    priority=row["priority"],
                    order=row["order"],
                )
                for row in rows
            ],
        )
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})


@conversation_router.post(
    "/harness/sessions/{session_id}/permissions/{request_id}",
    response={200: HarnessPermissionOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Resolve a harness permission request",
)
async def resolve_harness_permission(
    request: HttpRequest,
    session_id: uuid.UUID,
    request_id: uuid.UUID,
    payload: HarnessPermissionResolveIn,
):
    """Resolve a pending permission request (once|always|reject)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_PERMISSIONS):
        return api_key_permission_denied(APIKeyPermission.HARNESS_PERMISSIONS.value)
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
        outcome = await service.interactions.resolve_permission(
            session=session,
            request_id=request_id,
            response=payload.response,
        )
        return Status(
            200,
            HarnessPermissionOut(
                request_id=request_id,
                decision=outcome["decision"],
                remember=outcome["remember"],
            ),
        )
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, LookupError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@conversation_router.post(
    "/harness/sessions/{session_id}/questions/{question_id}",
    response={200: HarnessQuestionOut, 400: dict, 401: dict, 403: dict, 404: dict},
    summary="Answer a harness question request",
)
async def resolve_harness_question(
    request: HttpRequest,
    session_id: uuid.UUID,
    question_id: uuid.UUID,
    payload: HarnessQuestionResolveIn,
):
    """Submit answers for a pending question request (resumes the tool)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_PERMISSIONS):
        return api_key_permission_denied(APIKeyPermission.HARNESS_PERMISSIONS.value)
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
        outcome = await service.interactions.resolve_question(
            session=session,
            question_id=question_id,
            answers=payload.answers,
            reject=payload.reject,
        )
        return Status(
            200,
            HarnessQuestionOut(
                request_id=question_id,
                status=outcome["status"],
                resumed=bool(outcome.get("resumed", True)),
            ),
        )
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except (ValueError, LookupError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})
