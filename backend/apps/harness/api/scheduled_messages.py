"""REST endpoints for messages scheduled into a harness session."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessSession
from apps.harness.scheduled_messages.service import (
    ScheduledDraft,
    ScheduledMessageService,
    scheduled_message_payload,
)
from apps.harness.schemas import (
    HarnessScheduledMessageIn,
    HarnessScheduledMessageOut,
    HarnessScheduledMessagePatchIn,
    HarnessSessionOut,
)
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.generated.realtime_frontend import (
    HarnessScheduledMessage as ScheduledMessagePayload,
)

from . import common
from .common import Answer

scheduled_message_router = Router(tags=["harness"])

_RUN = APIKeyPermission.HARNESS_RUN

#: Errors a scheduling request answers (403, 404, 409, 400) instead of raising.
_SCHEDULE_ERRORS = (
    AuthenticationError,
    NotFoundError,
    ConflictError,
    ValueError,
    KeyError,
)

#: One scheduled-message change: the service call that returns the changed row.
_Change = Callable[[ScheduledMessageService, HarnessSession], HarnessScheduledMessage]


async def _scheduling_session(
    request: HttpRequest, session_id: uuid.UUID
) -> HarnessSession:
    """Return an owned session whose scheduled messages the caller may manage."""
    caller = await sync_to_async(common.member)(request)
    session = await sync_to_async(common.usable_session)(
        request, caller.org_id, session_id
    )
    common.require_session_owner(session, caller.user)
    return session


async def _change(
    request: HttpRequest, session_id: uuid.UUID, change: _Change
) -> ScheduledMessagePayload:
    """Apply one change to a session's scheduled messages and publish them."""
    session = await _scheduling_session(request, session_id)
    service = common.scheduled_message_service()
    row = await sync_to_async(change)(service, session)
    await service.publish(session.id)
    return scheduled_message_payload(row)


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
) -> Answer[ScheduledMessagePayload]:
    """Store a message the server sends at ``send_at``.

    At that time it starts a turn like ``/message``, or steers the running turn
    like ``/steer`` while the agent is working. A repeat with the same
    ``client_message_id`` moves the message to its ``send_at``; 409
    ``message_already_sent`` once it was sent or withdrawn, 409
    ``execution_interrupted`` when sending it before was cut off, and 503 while that
    still goes on.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def create(
        service: ScheduledMessageService, session: HarnessSession
    ) -> HarnessScheduledMessage:
        draft = ScheduledDraft(
            prompt=payload.prompt,
            send_at=payload.send_at,
            mode=payload.mode,
            model=payload.model,
            reasoning_effort=payload.reasoning_effort,
            skill_ids=payload.skill_ids,
            client_message_id=payload.client_message_id,
        )
        return service.create(session, draft, user_id=authenticated_user(request).id)

    try:
        return Status(201, await _change(request, session_id, create))
    except _SCHEDULE_ERRORS as exc:
        return common.error_answer(exc)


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
) -> Answer[ScheduledMessagePayload]:
    """Change ``send_at``; a failed message becomes pending again."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def reschedule(
        service: ScheduledMessageService, session: HarnessSession
    ) -> HarnessScheduledMessage:
        return service.reschedule(session, message_id, send_at=payload.send_at)

    try:
        return Status(200, await _change(request, session_id, reschedule))
    except _SCHEDULE_ERRORS as exc:
        return common.error_answer(exc)


@scheduled_message_router.delete(
    "/harness/sessions/{session_id}/scheduled-messages/{message_id}",
    response={200: HarnessScheduledMessageOut, 403: dict, 404: dict, 409: dict},
    summary="Withdraw a scheduled message before it is sent",
)
async def withdraw_harness_scheduled_message(
    request: HttpRequest, session_id: uuid.UUID, message_id: uuid.UUID
) -> Answer[ScheduledMessagePayload]:
    """Take the message back and return it, e.g. to edit it in the composer."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    def withdraw(
        service: ScheduledMessageService, session: HarnessSession
    ) -> HarnessScheduledMessage:
        return service.withdraw(session, message_id)

    try:
        return Status(200, await _change(request, session_id, withdraw))
    except (AuthenticationError, NotFoundError, ConflictError) as exc:
        return common.error_answer(exc)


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
) -> Answer[HarnessSessionOut]:
    """Deliver the message immediately, exactly as at its scheduled time.

    A failed delivery keeps the message with its reason and answers with the
    error, so the client can show it next to the message.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    try:
        session = await _scheduling_session(request, session_id)
        await common.scheduled_message_service().send_now(
            session, message_id, harness=common.resolve_harness_service()
        )
        return Status(202, await sync_to_async(common.fresh_session_out)(session.id))
    except _SCHEDULE_ERRORS as exc:
        return common.error_answer(exc)
