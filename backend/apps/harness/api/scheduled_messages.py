"""REST endpoints for messages scheduled into a harness session."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.presenters import session_to_out_with_unread
from apps.harness.schemas import (
    HarnessScheduledMessageIn,
    HarnessScheduledMessageOut,
    HarnessScheduledMessagePatchIn,
    HarnessSessionOut,
)
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.organizations.services import OrganizationService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id

from . import common

scheduled_message_router = Router(tags=["harness"])


async def _scheduling_session(request: HttpRequest, session_id: uuid.UUID):  # type: ignore[no-untyped-def]
    """Return an owned session whose scheduled messages the caller may manage."""
    from asgiref.sync import sync_to_async

    org_id = get_organization_id(request)
    await sync_to_async(OrganizationService().require_membership)(request.user, org_id)
    session = await sync_to_async(ConversationService().get_session)(session_id)
    await sync_to_async(common.owned_workspace)(request, org_id, session.workspace_id)
    SessionAccessService.require_external_owner(
        engine_id=getattr(session, "harness_id", "native"),
        owner_id=getattr(session, "created_by_id", None),
        user_id=request.user.id,
    )
    return session


@scheduled_message_router.post(
    "/harness/sessions/{session_id}/scheduled-messages",
    response={
        201: HarnessScheduledMessageOut,
        400: dict,
        403: dict,
        404: dict,
        409: dict,
    },
    summary="Schedule a message to be sent into a harness session later",
)
async def schedule_harness_message(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessScheduledMessageIn
):
    """Store a message the server sends at ``send_at``.

    At that time it starts a turn like ``/message``, or steers the running turn
    like ``/steer`` while the agent is working.
    """
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    from apps.harness.scheduled_messages.service import scheduled_message_payload

    try:
        session = await _scheduling_session(request, session_id)
        service = common.scheduled_message_service()
        row = await sync_to_async(service.create)(
            session,
            user_id=request.user.id,
            prompt=payload.prompt,
            send_at=payload.send_at,
            mode=payload.mode,
            model=payload.model,
            reasoning_effort=payload.reasoning_effort,
            skill_ids=payload.skill_ids,
        )
        await service.publish(session.id)
        return Status(201, scheduled_message_payload(row))
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@scheduled_message_router.patch(
    "/harness/sessions/{session_id}/scheduled-messages/{message_id}",
    response={
        200: HarnessScheduledMessageOut,
        400: dict,
        403: dict,
        404: dict,
        409: dict,
    },
    summary="Move a scheduled message to another time",
)
async def reschedule_harness_message(
    request: HttpRequest,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: HarnessScheduledMessagePatchIn,
):
    """Change ``send_at``; a failed message becomes pending again."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    from apps.harness.scheduled_messages.service import scheduled_message_payload

    try:
        session = await _scheduling_session(request, session_id)
        service = common.scheduled_message_service()
        row = await sync_to_async(service.reschedule)(
            session, message_id, send_at=payload.send_at
        )
        await service.publish(session.id)
        return Status(200, scheduled_message_payload(row))
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})
    except (ValueError, KeyError) as exc:
        return Status(400, {"detail": str(exc), "code": "validation_error"})


@scheduled_message_router.delete(
    "/harness/sessions/{session_id}/scheduled-messages/{message_id}",
    response={200: HarnessScheduledMessageOut, 403: dict, 404: dict, 409: dict},
    summary="Withdraw a scheduled message before it is sent",
)
async def withdraw_harness_scheduled_message(
    request: HttpRequest, session_id: uuid.UUID, message_id: uuid.UUID
):
    """Delete the message and return it, e.g. to edit it in the composer."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    from apps.harness.scheduled_messages.service import scheduled_message_payload

    try:
        session = await _scheduling_session(request, session_id)
        service = common.scheduled_message_service()
        row = await sync_to_async(service.withdraw)(session, message_id)
        await service.publish(session.id)
        return Status(200, scheduled_message_payload(row))
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": exc.code})
    except NotFoundError as exc:
        return Status(404, {"detail": exc.message, "code": exc.code})
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})


@scheduled_message_router.post(
    "/harness/sessions/{session_id}/scheduled-messages/{message_id}/send",
    response={
        202: HarnessSessionOut,
        400: dict,
        403: dict,
        404: dict,
        409: dict,
    },
    summary="Send a scheduled message now",
)
async def send_harness_scheduled_message(
    request: HttpRequest, session_id: uuid.UUID, message_id: uuid.UUID
):
    """Deliver the message immediately, exactly as at its scheduled time.

    A failed delivery keeps the message with its reason and answers with the
    error, so the client can show it next to the message.
    """
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    from asgiref.sync import sync_to_async

    try:
        session = await _scheduling_session(request, session_id)
        await common.scheduled_message_service().send_now(
            session, message_id, harness=common.resolve_harness_service()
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
