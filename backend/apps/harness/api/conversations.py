"""REST endpoints for saved conversations: feeds, timelines, todos and gates."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any

from django.http import HttpRequest
from ninja import Query, Router, Status
from pydantic import JsonValue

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
from apps.harness.sessions.conversations import ConversationService
from apps.runners.services.domains.workspace_access import workspace_allows
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, NotFoundError
from common.workspace_sharing import WorkspaceAccess

from . import common
from .common import Answer

conversation_router = Router(tags=["harness"])

_READ = APIKeyPermission.HARNESS_READ
_GATES = APIKeyPermission.HARNESS_PERMISSIONS

#: Errors a gate decision answers (403, 404, 400) instead of raising.
_GATE_ERRORS = (AuthenticationError, NotFoundError, ValueError, LookupError)


def _conversation_out(row: dict[str, Any]) -> HarnessConversationOut:
    """Map one conversation-feed row."""
    return HarnessConversationOut(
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


@conversation_router.get(
    "/harness/conversations/",
    response={200: list[HarnessConversationOut], 403: dict},
    summary="List harness conversations across the workspaces the caller uses",
)
def list_harness_conversations(
    request: HttpRequest,
) -> Answer[list[HarnessConversationOut]]:
    """Return root sessions across the workspaces the caller may use in the org.

    These are the caller's workspaces and those shared with them for use.
    """
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    caller = common.member(request)
    workspaces = common.runner_service().runner_lifecycle.list_workspaces(
        organization_id=caller.org_id,
        visible_to=caller.user,
    )
    rows = ConversationService().list_conversations(
        workspace_ids=[
            workspace.id
            for workspace in workspaces
            if workspace_allows(workspace, caller.user.id, WorkspaceAccess.USE)
        ]
    )
    return Status(200, [_conversation_out(row) for row in rows])


def _mark_read(conversations: ConversationService, session_id: uuid.UUID) -> None:
    conversations.mark_session_read(session_id)


def _mark_unread(conversations: ConversationService, session_id: uuid.UUID) -> None:
    conversations.mark_session_unread(session_id)


def _session_flag(
    request: HttpRequest,
    session_id: uuid.UUID,
    flag: Callable[[ConversationService, uuid.UUID], None],
) -> Answer[None]:
    """Set one per-user flag on an owned session (204, 404 when not owned)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    caller = common.member(request)
    try:
        session = common.usable_session(request, caller.org_id, session_id)
        flag(ConversationService(), session.id)
    except NotFoundError as exc:
        return common.error_answer(exc)
    return Status(204, None)


@conversation_router.post(
    "/harness/sessions/{session_id}/read",
    response={204: None, 403: dict, 404: dict},
    summary="Mark a harness session as read",
)
def mark_harness_session_read(
    request: HttpRequest, session_id: uuid.UUID
) -> Answer[None]:
    """Record that the user opened a harness session (dashboard unread)."""
    return _session_flag(request, session_id, _mark_read)


@conversation_router.post(
    "/harness/sessions/{session_id}/unread",
    response={204: None, 403: dict, 404: dict},
    summary="Mark a harness session as unread",
)
def mark_harness_session_unread(
    request: HttpRequest, session_id: uuid.UUID
) -> Answer[None]:
    """Record that the user explicitly marked a harness session unread."""
    return _session_flag(request, session_id, _mark_unread)


@conversation_router.post(
    "/harness/sessions/{session_id}/messages/{message_id}/notice-dismiss",
    response={204: None, 403: dict, 404: dict},
    summary="Dismiss the stopped/failed notice of a harness message",
)
def dismiss_harness_notice(
    request: HttpRequest, session_id: uuid.UUID, message_id: uuid.UUID
) -> Answer[None]:
    """Persist that the user dismissed one stopped/failed notice."""

    def dismiss(conversations: ConversationService, owned_id: uuid.UUID) -> None:
        conversations.dismiss_notice(owned_id, message_id)

    return _session_flag(request, session_id, dismiss)


def _timeline(
    request: HttpRequest,
    caller: common.Member,
    session_id: uuid.UUID,
    window: TimelineWindowIn,
) -> dict[str, Any]:
    """Return the timeline envelope of an owned session."""
    conversations = ConversationService()
    session = common.usable_session(request, caller.org_id, session_id)
    service = common.resolve_harness_service()
    return timeline_to_out(
        conversations,
        session,
        TimelineSources(
            interactions=service.interactions,
            pending_steers=service.list_pending_steers,
            scheduled_messages=common.scheduled_message_service().snapshot,
        ),
        TimelineBounds(limit=window.limit, before=window.before, since=window.since),
    )


@conversation_router.get(
    "/harness/sessions/{session_id}/timeline",
    response={200: dict, 403: dict, 404: dict},
    summary="Load session messages with lightweight part projections",
)
def get_harness_timeline(
    request: HttpRequest,
    session_id: uuid.UUID,
    window: Query[TimelineWindowIn],
) -> Answer[dict[str, Any]]:
    """Return the session envelope without heavyweight detail fields.

    All messages by default. ``limit`` keeps the newest ones of the range
    from ``since`` (inclusive) up to ``before`` (exclusive), both message
    positions; ``older_count`` is how many messages precede the returned ones.
    """
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    caller = common.member(request)
    try:
        return Status(200, _timeline(request, caller, session_id, window))
    except NotFoundError as exc:
        return common.error_answer(exc)


@conversation_router.get(
    "/harness/sessions/{session_id}/parts/{part_id}",
    response={200: dict, 403: dict, 404: dict},
    summary="Load one full harness part by ID",
)
def get_harness_part(
    request: HttpRequest, session_id: uuid.UUID, part_id: uuid.UUID
) -> Answer[dict[str, Any]]:
    """Return full detail for one part in an owned session."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    caller = common.member(request)
    try:
        session = common.usable_session(request, caller.org_id, session_id)
        part = ConversationService().get_part(session.id, part_id)
    except NotFoundError as exc:
        return common.error_answer(exc)
    return Status(200, part_to_out(part))


@conversation_router.get(
    "/harness/sessions/{session_id}/todos",
    response={200: list[HarnessTodoOut], 403: dict, 404: dict},
    summary="List todos of a harness session",
)
def list_harness_todos(
    request: HttpRequest, session_id: uuid.UUID
) -> Answer[list[HarnessTodoOut]]:
    """Return persisted todos of a session (owner-scoped)."""
    if not check_api_key_permission(request, _READ):
        return api_key_permission_denied(_READ.value)
    caller = common.member(request)
    try:
        session = common.usable_session(request, caller.org_id, session_id)
        rows = ConversationService().list_todos(session.id)
    except NotFoundError as exc:
        return common.error_answer(exc)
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
) -> Answer[HarnessPermissionOut]:
    """Resolve a pending permission request (once|always|reject)."""
    if not check_api_key_permission(request, _GATES):
        return api_key_permission_denied(_GATES.value)

    async def resolve(call: common.SessionRequest) -> Status[HarnessPermissionOut]:
        outcome = await call.service.interactions.resolve_permission(
            session=call.session, request_id=request_id, response=payload.response
        )
        return Status(
            200,
            HarnessPermissionOut(
                request_id=request_id,
                decision=outcome["decision"],
                remember=outcome["remember"],
            ),
        )

    return await common.owner_action(request, session_id, resolve, _GATE_ERRORS)


def _json_answers(answers: Sequence[str | Sequence[str]]) -> list[JsonValue]:
    """Return question answers (a choice or a multi-select list each) as JSON."""
    values: list[JsonValue] = []
    for answer in answers:
        if isinstance(answer, str):
            values.append(answer)
        else:
            choices: list[JsonValue] = [*answer]
            values.append(choices)
    return values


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
) -> Answer[HarnessQuestionOut]:
    """Submit answers for a pending question request (resumes the tool)."""
    if not check_api_key_permission(request, _GATES):
        return api_key_permission_denied(_GATES.value)

    async def answer(call: common.SessionRequest) -> Status[HarnessQuestionOut]:
        outcome = await call.service.interactions.resolve_question(
            session=call.session,
            question_id=question_id,
            answers=_json_answers(payload.answers),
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

    return await common.owner_action(request, session_id, answer, _GATE_ERRORS)
