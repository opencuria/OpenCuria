"""Shared request helpers for the harness REST endpoints.

Endpoints resolve services through these functions at call time, so tests
can replace a service on this module.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Status

from apps.accounts.api_auth import authenticated_user
from apps.accounts.models import User
from apps.harness.contracts.commands import MESSAGE_ALREADY_SENT_CODE
from apps.harness.execution.service import HarnessFacade, get_harness_service
from apps.harness.models.sessions import HarnessSession
from apps.harness.presenters import session_to_out_with_unread
from apps.harness.scheduled_messages.service import ScheduledMessageService
from apps.harness.schemas import HarnessSessionOut
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.organizations.services.organizations import OrganizationService
from apps.runners.services.composition import RunnerService, get_runner_service
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
)
from common.request_context import get_organization_id
from common.workspace_sharing import WorkspaceAccess

_Body = TypeVar("_Body")

#: The ``{"detail", "code"}`` body of every harness error answer.
ErrorBody = dict[str, str]
#: A harness answer: the body or an error.
Answer = Status[_Body] | Status[ErrorBody]

#: HTTP status of the service errors endpoints answer instead of raising.
_SERVICE_ERROR_STATUS: tuple[tuple[type[ServiceError], int], ...] = (
    (NotFoundError, 404),
    (ConflictError, 409),
)


@dataclass(frozen=True)
class Member:
    """An active member of the request's organization."""

    org_id: uuid.UUID
    user: User


@dataclass(frozen=True)
class SessionRequest:
    """An owned session, its caller and the harness service driving it."""

    caller: Member
    session: HarnessSession
    service: HarnessFacade


def runner_service() -> RunnerService:
    """Return the runners service (owner scoping lives there)."""
    return get_runner_service()


def resolve_harness_service() -> HarnessFacade:
    """Resolve persisted command submission for the API process."""
    return get_harness_service()


def service_for(service: HarnessFacade, client_id: uuid.UUID | None) -> HarnessFacade:
    """Return the facade that does what a client asks under this id once.

    However often the request arrives, it takes effect once, and each time it is
    answered with what came of it.
    """
    return service if client_id is None else service.for_message(client_id)


async def deliver(sending: Awaitable[object]) -> None:
    """Send a message; one that reached the chat another way is delivered too."""
    try:
        await sending
    except ConflictError as exc:
        if exc.code != MESSAGE_ALREADY_SENT_CODE:
            raise


def scheduled_message_service() -> ScheduledMessageService:
    """Resolve the scheduled-message service (tests inject fakes)."""
    return ScheduledMessageService()


def non_empty(value: str) -> str | None:
    """Return the stripped string or None when blank (edit no-op)."""
    stripped = (value or "").strip()
    return stripped or None


def error_answer(exc: Exception, *, auth_status: int = 403) -> Status[ErrorBody]:
    """Answer a service error by its type, anything else as a validation error.

    *auth_status* is the status of an authentication failure (settings and
    catalogs answer 401).
    """
    if isinstance(exc, AuthenticationError):
        return Status(auth_status, {"detail": exc.message, "code": exc.code})
    if isinstance(exc, ServiceError):
        for error_type, status in _SERVICE_ERROR_STATUS:
            if isinstance(exc, error_type):
                return Status(status, {"detail": exc.message, "code": exc.code})
    return Status(400, {"detail": str(exc), "code": "validation_error"})


def member(request: HttpRequest) -> Member:
    """Require an active membership in the request's organization."""
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    OrganizationService().require_membership(user, org_id)
    return Member(org_id=org_id, user=user)


def usable_workspace_id(
    request: HttpRequest,
    org_id: uuid.UUID,
    workspace_id: uuid.UUID,
    access: WorkspaceAccess = WorkspaceAccess.USE,
) -> uuid.UUID:
    """Confirm a workspace the active member may reach with *access* (else 404).

    Chats need the ``use`` access: the owner's, or a workspace shared with
    the member for use or management.
    """
    if not runner_service().workspace_access.has_active_access(
        authenticated_user(request).id,
        workspace_id,
        organization_id=org_id,
        access=access,
    ):
        raise NotFoundError("Workspace", str(workspace_id))
    return workspace_id


def usable_session(
    request: HttpRequest, org_id: uuid.UUID, session_id: uuid.UUID
) -> HarnessSession:
    """Return a session whose workspace the requesting member may use."""
    session = ConversationService().get_session(session_id)
    usable_workspace_id(request, org_id, session.workspace_id)
    return session


def require_session_removal(
    request: HttpRequest, org_id: uuid.UUID, session: HarnessSession
) -> None:
    """Require the chat's starter or a member who manages its workspace (403)."""

    def manages_workspace() -> bool:
        try:
            usable_workspace_id(
                request, org_id, session.workspace_id, WorkspaceAccess.MANAGE
            )
        except NotFoundError:
            return False
        return True

    SessionAccessService.require_removal(
        session,
        user_id=authenticated_user(request).id,
        manages_workspace=manages_workspace,
    )


async def async_member(request: HttpRequest) -> Member:
    """Require an active membership (from async endpoints)."""
    return await sync_to_async(member)(request)


async def session_request(
    request: HttpRequest, caller: Member, session_id: uuid.UUID
) -> SessionRequest:
    """Resolve the harness service and the caller's owned session."""
    service = resolve_harness_service()
    session = await sync_to_async(usable_session)(request, caller.org_id, session_id)
    return SessionRequest(caller=caller, session=session, service=service)


def require_session_owner(session: HarnessSession, user: User) -> None:
    """Require the session owner when the session uses a personal engine account."""
    SessionAccessService.require_external_owner(
        engine_id=session.harness_id,
        owner_id=session.created_by_id,
        user_id=user.id,
    )


def owner_denied(session: HarnessSession, user: User) -> Status[ErrorBody] | None:
    """Return the 403 answer when *user* may not drive *session*'s engine."""
    try:
        require_session_owner(session, user)
    except AuthenticationError as exc:
        return Status(403, {"detail": exc.message, "code": "permission_denied"})
    return None


def org_admin_denied(
    request: HttpRequest, org_id: uuid.UUID
) -> Status[ErrorBody] | None:
    """Return a 403 response unless the user administers the organization.

    Organization-wide harness settings apply to every member's runs, so only
    admins may change them; members keep read access for their own runs.
    """
    organizations = OrganizationService()
    user = authenticated_user(request)
    organizations.require_membership(user, org_id)
    if organizations.get_user_role(user, org_id) != "admin":
        return Status(403, {"detail": "Admin role required", "code": "forbidden"})
    return None


def session_out(session: HarnessSession) -> HarnessSessionOut:
    """Map a session with its unread and attention flags."""
    return session_to_out_with_unread(ConversationService(), session)


def fresh_session_out(session_id: uuid.UUID) -> HarnessSessionOut:
    """Re-read a session after a command and map it."""
    return session_out(ConversationService().get_session(session_id))


async def owner_action(
    request: HttpRequest,
    session_id: uuid.UUID,
    action: Callable[[SessionRequest], Awaitable[Status[_Body]]],
    errors: tuple[type[Exception], ...],
) -> Answer[_Body]:
    """Run *action* on an owned session whose engine the caller may drive.

    Routes check the API key scope first. A caller who may not use the
    session's personal engine account gets 403 ``permission_denied``;
    *errors* are answered instead of raised.
    """
    caller = await async_member(request)
    try:
        call = await session_request(request, caller, session_id)
        if denied := owner_denied(call.session, caller.user):
            return denied
        return await action(call)
    except errors as exc:
        return error_answer(exc)
