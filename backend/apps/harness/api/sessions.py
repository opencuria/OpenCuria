"""REST endpoints for harness sessions: create, prompt, steer, fork, edit and stop."""

from __future__ import annotations

import uuid
from dataclasses import replace

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.contracts.runs import EditOptions, NewSession, StartRunOptions
from apps.harness.contracts.steering import SteerEntry
from apps.harness.execution.service import HarnessFacade
from apps.harness.models.sessions import HarnessSession
from apps.harness.presenters import session_to_out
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
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id

from . import common
from .common import Answer

session_router = Router(tags=["harness"])

_RUN = APIKeyPermission.HARNESS_RUN

#: Errors a run request answers (403, 404, 409, 400) instead of raising.
_RUN_ERRORS = (AuthenticationError, NotFoundError, ConflictError, ValueError, KeyError)


def _steer_to_out(entry: SteerEntry) -> HarnessSteerOut:
    """Map a :class:`SteerEntry` to its response schema."""
    return HarnessSteerOut(
        id=uuid.UUID(entry.id),
        content=entry.content,
        skill_ids=list(entry.skills.ids),
        client_message_ids=list(entry.client_message_ids),
        created_at=entry.created_at,
    )


@session_router.get(
    "/workspaces/{workspace_id}/harness/sessions/",
    response={200: list[HarnessSessionOut], 403: dict, 404: dict},
    summary="List harness sessions for a workspace",
)
def list_harness_sessions(
    request: HttpRequest, workspace_id: uuid.UUID
) -> Answer[list[HarnessSessionOut]]:
    """Return all harness sessions of a workspace (owner-scoped)."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_READ):
        return api_key_permission_denied(APIKeyPermission.HARNESS_READ.value)
    org_id = get_organization_id(request)
    try:
        common.usable_workspace_id(request, org_id, workspace_id)
        return Status(200, _workspace_sessions(workspace_id))
    except NotFoundError as exc:
        return common.error_answer(exc)


def _workspace_sessions(workspace_id: uuid.UUID) -> list[HarnessSessionOut]:
    """Map every session of a workspace with its unread and attention flags."""
    conversations = ConversationService()
    sessions = conversations.list_sessions(workspace_id)
    unread_map = conversations.unread_for_sessions(sessions)
    attention_map = conversations.attention_for_sessions(sessions)
    return [
        session_to_out(
            session,
            unread=unread_map.get(session.id, False),
            manual_unread=session.manual_unread_at is not None,
            attention=attention_map.get(session.id),
        )
        for session in sessions
    ]


def _create_session(
    request: HttpRequest,
    service: HarnessFacade,
    payload: HarnessSessionCreateIn,
    workspace_id: uuid.UUID,
) -> HarnessSession:
    """Create the session row of a new chat in an owned workspace.

    A client that repeats its first message gets the chat it created before.
    """
    org_id = get_organization_id(request)
    user_id = authenticated_user(request).id
    chosen = payload.client_message_id
    return service.create_session(
        NewSession(
            id=uuid.uuid5(workspace_id, f"{user_id}:{chosen}") if chosen else None,
            workspace_id=common.usable_workspace_id(request, org_id, workspace_id),
            organization_id=org_id,
            prompt=payload.prompt,
            agent_name=payload.agent_name or "build",
            harness_id=payload.harness_id,
            connection_id=payload.connection_id,
            mode=payload.mode or "build",
            model=payload.model or "",
            reasoning_effort=payload.reasoning_effort or "",
            user_id=user_id,
        ),
    )


async def _start_first_run(
    request: HttpRequest,
    service: HarnessFacade,
    session: HarnessSession,
    payload: HarnessSessionCreateIn,
) -> None:
    """Start a new chat's first run; a refused run leaves no empty chat behind."""
    try:
        await common.service_for(service, payload.client_message_id).start_run(
            session,
            payload.prompt,
            StartRunOptions(
                organization_id=get_organization_id(request),
                workspace_id=str(session.workspace_id),
                user_id=authenticated_user(request).id,
                skill_ids=payload.skill_ids,
            ),
        )
    except Exception:
        await ConversationService().discard_empty_chat(session)
        raise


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
) -> Answer[HarnessSessionOut]:
    """Create a session and dispatch the first prompt as a background run."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    try:
        service = common.resolve_harness_service()
        session = await sync_to_async(_create_session)(
            request, service, payload, workspace_id
        )
        await _start_first_run(request, service, session, payload)
        return Status(201, await sync_to_async(common.fresh_session_out)(session.id))
    except AuthenticationError as exc:
        status = 403 if exc.code == "authentication_error" else 401
        return Status(status, {"detail": exc.message, "code": exc.code})
    except (NotFoundError, ConflictError, ValueError, KeyError) as exc:
        return common.error_answer(exc)


def _with_run_settings(
    service: HarnessFacade, session: HarnessSession, payload: HarnessMessageIn
) -> HarnessSession:
    """Switch mode, model and effort of an idle session before its next run.

    A repeated message changes nothing: its settings were applied the first time.
    """
    if service.is_running(session.id) or service.is_message_taken(session.id):
        return session
    settings = SessionSettingsService()
    if payload.mode and payload.mode.strip():
        session = settings.set_mode(session.id, payload.mode)
    if payload.model and payload.model.strip():
        session = settings.set_model(session.id, payload.model)
    if payload.reasoning_effort and payload.reasoning_effort.strip():
        session = settings.set_reasoning_effort(session.id, payload.reasoning_effort)
    return session


async def _send_message(
    call: common.SessionRequest, payload: HarnessMessageIn
) -> HarnessSessionOut:
    """Start a follow-up run (settings switch only while idle)."""
    session, caller = call.session, call.caller
    service = common.service_for(call.service, payload.client_message_id)
    SessionAccessService.require_user_promptable(session.parent_id)
    session = await sync_to_async(_with_run_settings)(service, session, payload)
    await common.deliver(
        service.start_run(
            session,
            payload.prompt,
            StartRunOptions(
                organization_id=caller.org_id,
                workspace_id=str(session.workspace_id),
                user_id=caller.user.id,
                skill_ids=payload.skill_ids,
            ),
        )
    )
    return await sync_to_async(common.fresh_session_out)(session.id)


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
) -> Answer[HarnessSessionOut]:
    """Start a follow-up run on an idle session (409 when busy)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    async def send(call: common.SessionRequest) -> Status[HarnessSessionOut]:
        return Status(202, await _send_message(call, payload))

    return await common.owner_action(request, session_id, send, _RUN_ERRORS)


async def _engine_request(
    request: HttpRequest,
    caller: common.Member,
    session_id: uuid.UUID,
    client_id: uuid.UUID | None,
) -> common.SessionRequest:
    """Return an owned session whose engine the caller may drive.

    Its service does what is asked under *client_id* once.
    """
    call = await common.session_request(request, caller, session_id)
    common.require_session_owner(call.session, caller.user)
    return replace(call, service=common.service_for(call.service, client_id))


@session_router.post(
    "/harness/sessions/{session_id}/steer",
    response={202: HarnessSteerOut, 400: dict, 403: dict, 404: dict, 409: dict},
    summary="Send a message into the running turn of a harness session",
)
async def steer_harness_session(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessSteerIn
) -> Answer[HarnessSteerOut]:
    """Queue a message the active run picks up at its next step boundary.

    Answers 409 ``no_active_run`` when the run already ended; clients then
    send the message as a regular prompt, with the same ``client_message_id``. A
    message still queued when the run settles automatically starts a follow-up run.
    409 ``message_already_sent``: a regular prompt already took this message.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        call = await _engine_request(
            request, caller, session_id, payload.client_message_id
        )
        entry = await call.service.steer_run(
            call.session,
            payload.prompt,
            user_id=caller.user.id,
            skill_ids=payload.skill_ids,
        )
    except _RUN_ERRORS as exc:
        return common.error_answer(exc)
    return Status(202, _steer_to_out(entry))


@session_router.delete(
    "/harness/sessions/{session_id}/steer/{steer_id}",
    response={200: HarnessSteerOut, 403: dict, 404: dict},
    summary="Withdraw a queued message before the running turn picked it up",
)
async def withdraw_harness_steer(
    request: HttpRequest,
    session_id: uuid.UUID,
    steer_id: uuid.UUID,
    client_request_id: uuid.UUID | None = None,
) -> Answer[HarnessSteerOut]:
    """Remove a queued message; 404 ``not_found`` once the run consumed it.

    A repeat with the same ``client_request_id`` is answered like the first one.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        call = await _engine_request(request, caller, session_id, client_request_id)
        entry = await call.service.withdraw_steer(call.session, str(steer_id))
    except (AuthenticationError, NotFoundError) as exc:
        return common.error_answer(exc)
    return Status(200, _steer_to_out(entry))


@session_router.post(
    "/harness/sessions/{session_id}/fork",
    response={201: HarnessSessionOut, 400: dict, 403: dict, 404: dict},
    summary="Fork a harness session (read-only, works while busy)",
)
async def fork_harness_session(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessForkIn
) -> Answer[HarnessSessionOut]:
    """Fork a session through the selected assistant answer."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        session = await sync_to_async(common.usable_session)(
            request, caller.org_id, session_id
        )
        forked = await ConversationService().fork_session(
            session.id, payload.message_id
        )
        return Status(201, await sync_to_async(common.session_out)(forked))
    except (NotFoundError, ValueError, KeyError) as exc:
        return common.error_answer(exc)


async def _edit_message(
    call: common.SessionRequest, message_id: uuid.UUID, payload: HarnessMessageEditIn
) -> HarnessSessionOut:
    """Edit a user message and rerun the session from there."""
    session, caller = call.session, call.caller
    service = common.service_for(call.service, payload.client_message_id)
    await common.deliver(
        service.edit_user_message(
            session.id,
            message_id=message_id,
            prompt=payload.prompt,
            options=EditOptions(
                mode=common.non_empty(payload.mode),
                model=common.non_empty(payload.model),
                reasoning_effort=common.non_empty(payload.reasoning_effort),
                skill_ids=payload.skill_ids or None,
                organization_id=caller.org_id,
                workspace_id=str(session.workspace_id),
                user_id=caller.user.id,
            ),
        )
    )
    return await sync_to_async(common.fresh_session_out)(session.id)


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
) -> Answer[HarnessSessionOut]:
    """Edit a user message, drop the suffix, and start a rerun (409 busy)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)

    async def edit(call: common.SessionRequest) -> Status[HarnessSessionOut]:
        return Status(202, await _edit_message(call, message_id, payload))

    return await common.owner_action(request, session_id, edit, _RUN_ERRORS)


def _rename(
    request: HttpRequest, caller: common.Member, session_id: uuid.UUID, title: str
) -> HarnessSessionOut:
    """Rename an owned session."""
    session = common.usable_session(request, caller.org_id, session_id)
    if not (title or "").strip():
        raise ValueError("title must not be empty")
    return common.session_out(SessionSettingsService().update_title(session.id, title))


@session_router.patch(
    "/harness/sessions/{session_id}",
    response={200: HarnessSessionOut, 400: dict, 403: dict, 404: dict},
    summary="Update a harness session (title)",
)
async def patch_harness_session(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessSessionPatchIn
) -> Answer[HarnessSessionOut]:
    """Rename a harness session (owner-scoped)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        out = await sync_to_async(_rename)(request, caller, session_id, payload.title)
    except (NotFoundError, ValueError, KeyError) as exc:
        return common.error_answer(exc)
    return Status(200, out)


@session_router.delete(
    "/harness/sessions/{session_id}",
    response={204: None, 403: dict, 404: dict, 409: dict},
    summary="Delete a harness session",
)
async def delete_harness_session(
    request: HttpRequest, session_id: uuid.UUID
) -> Answer[None]:
    """Delete a session, aborting any active run first.

    Its starter deletes it, and so do members who manage its workspace.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        call = await common.session_request(request, caller, session_id)
        await sync_to_async(common.require_session_removal)(
            request, caller.org_id, call.session
        )
        await call.service.delete_session(call.session.id)
    except (NotFoundError, ConflictError, AuthenticationError) as exc:
        return common.error_answer(exc)
    return Status(204, None)


def _switch_mode(
    service: HarnessFacade, session: HarnessSession, mode: str
) -> HarnessSessionOut:
    """Switch the mode of an idle session (409 while a run is active)."""
    if service.is_running(session.id):
        raise ConflictError(f"Harness session '{session.id}' already has an active run")
    return common.session_out(SessionSettingsService().set_mode(session.id, mode))


@session_router.patch(
    "/harness/sessions/{session_id}/mode",
    response={200: HarnessSessionOut, 400: dict, 403: dict, 404: dict, 409: dict},
    summary="Switch a harness session's plan|build mode (idle only)",
)
async def set_harness_session_mode(
    request: HttpRequest, session_id: uuid.UUID, payload: HarnessModeIn
) -> Answer[HarnessSessionOut]:
    """Switch mode on an idle session (409 when a run is active)."""
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        call = await common.session_request(request, caller, session_id)
        out = await sync_to_async(_switch_mode)(
            call.service, call.session, payload.mode
        )
    except (NotFoundError, ConflictError, ValueError, KeyError) as exc:
        return common.error_answer(exc)
    return Status(200, out)


@session_router.post(
    "/harness/sessions/{session_id}/abort",
    response={200: HarnessSessionOut, 403: dict, 404: dict, 409: dict},
    summary="Abort the active run of a harness session",
)
async def abort_harness_session(
    request: HttpRequest,
    session_id: uuid.UUID,
    client_request_id: uuid.UUID | None = None,
) -> Answer[HarnessSessionOut]:
    """Cancel the active run task and mark message/parts aborted.

    A repeat with the same ``client_request_id`` is answered like the first one: it
    does not stop a run that started since.
    """
    if not check_api_key_permission(request, _RUN):
        return api_key_permission_denied(_RUN.value)
    caller = await common.async_member(request)
    try:
        call = await common.session_request(request, caller, session_id)
        service = common.service_for(call.service, client_request_id)
        aborted = await service.abort_run(call.session.id)
        return Status(200, await sync_to_async(common.session_out)(aborted))
    except (NotFoundError, ConflictError) as exc:
        return common.error_answer(exc)
