"""REST API for owner-scoped personal scheduled tasks."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TypeVar

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.services.organizations import OrganizationService
from apps.runners.services.composition import get_runner_service
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.workspace_sharing import WorkspaceAccess

from .models import ScheduledTask, ScheduledTaskRun
from .schemas import (
    ScheduledTaskIn,
    ScheduledTaskOut,
    ScheduledTaskPatchIn,
    ScheduledTaskRunOut,
)

scheduled_task_router = Router(tags=["scheduled-tasks"])

_Body = TypeVar("_Body")
#: An error answer: ``{"detail", "code"}``.
_Error = Status[dict[str, str]]
Answer = Status[_Body] | _Error
_ERRORS: dict[int, type] = {400: dict, 403: dict, 404: dict}


def _service() -> ScheduledTaskService:
    return ScheduledTaskService()


class _OrganizationNotFoundError(Exception):
    """Internal signal for an inaccessible organization scope."""


def _require_membership(request: HttpRequest, org_id: uuid.UUID) -> None:
    """Validate org scope and convert missing/foreign orgs into API 404s."""
    try:
        OrganizationService().require_membership(authenticated_user(request), org_id)
    except NotFoundError as exc:
        raise _OrganizationNotFoundError(exc.message) from exc


def _not_found(exc: NotFoundError) -> _Error:
    return Status(404, {"detail": exc.message, "code": exc.code})


def _invalid(exc: Exception) -> _Error:
    return Status(400, {"detail": str(exc), "code": "validation_error"})


def _scope(
    request: HttpRequest, permission: APIKeyPermission, *, member: bool = True
) -> uuid.UUID | _Error:
    """Return the request's organization, or the answer refusing the request.

    The API key must grant *permission*; with *member* the caller must belong
    to the organization (otherwise the owned workspace check decides).
    """
    if not check_api_key_permission(request, permission):
        return api_key_permission_denied(permission.value)
    return _organization(request, member=member)


def _organization(request: HttpRequest, *, member: bool = True) -> uuid.UUID | _Error:
    """Return the request's organization after the API key scope check.

    Async routes check the scope first themselves, then read this in a thread.
    """
    try:
        org_id = get_organization_id(request)
        if member:
            _require_membership(request, org_id)
    except _OrganizationNotFoundError as exc:
        return Status(404, {"detail": str(exc), "code": "not_found"})
    except (AuthenticationError, ValueError) as exc:
        return _invalid(exc)
    return org_id


@dataclass(frozen=True)
class _Caller:
    """The organization and user an async route acts for (scope checked)."""

    organization_id: uuid.UUID
    user_id: int

    async def task(self, task_id: uuid.UUID) -> ScheduledTask:
        """Return one of the caller's scheduled tasks."""
        return await sync_to_async(_service().get)(
            task_id, organization_id=self.organization_id, owner_id=self.user_id
        )


async def _caller(request: HttpRequest) -> _Caller | _Error:
    """Return who an async route acts for, after its API key scope check."""
    scope = await sync_to_async(_organization)(request)
    if isinstance(scope, Status):
        return scope
    return _Caller(organization_id=scope, user_id=authenticated_user(request).id)


def _guarded(call: Callable[[], Status[_Body]]) -> Answer[_Body]:
    """Run a service call; answer its not-found and validation errors."""
    try:
        return call()
    except NotFoundError as exc:
        return _not_found(exc)
    except ValueError as exc:
        return _invalid(exc)


async def _guarded_async(call: Callable[[], Awaitable[Status[_Body]]]) -> Answer[_Body]:
    """Await a service call; answer its not-found and validation errors."""
    try:
        return await call()
    except NotFoundError as exc:
        return _not_found(exc)
    except ValueError as exc:
        return _invalid(exc)


def _task_out(task: ScheduledTask) -> ScheduledTaskOut:
    return ScheduledTaskOut.model_validate(
        {
            "id": task.id,
            "name": task.name,
            "workspace_id": task.workspace_id,
            **task.run_settings(),
            "run_date": task.run_date,
            "enabled": task.enabled,
            "is_running": getattr(task, "is_running", False),
            "next_run_at": task.next_run_at,
            "created_at": task.created_at,
            "updated_at": task.updated_at,
        }
    )


def _run_out(run: ScheduledTaskRun) -> ScheduledTaskRunOut:
    message = run.assistant_message
    return ScheduledTaskRunOut.model_validate(
        {
            "id": run.id,
            "scheduled_for": run.scheduled_for,
            "trigger": run.trigger,
            "configuration_snapshot": run.configuration_snapshot or {},
            "status": run.status,
            "session_id": run.session_id,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "error": run.error,
            "reason": run.reason,
            "assistant_finish": message.finish if message else "",
            "assistant_error": message.error if message else "",
        }
    )


async def _usable_workspace_id(
    request: HttpRequest, org_id: uuid.UUID, workspace_id: uuid.UUID
) -> uuid.UUID:
    """Return *workspace_id* once the caller may schedule work in it."""
    workspace = await sync_to_async(
        get_runner_service().workspace_access.get_workspace_for_user
    )(
        workspace_id,
        user=authenticated_user(request),
        organization_id=org_id,
        access=WorkspaceAccess.USE,
    )
    return workspace.id


@scheduled_task_router.get(
    "/scheduled-tasks/", response={200: list[ScheduledTaskOut], **_ERRORS}
)
def list_scheduled_tasks(request: HttpRequest) -> Answer[list[ScheduledTaskOut]]:
    """List the caller's scheduled tasks in the organization."""
    scope = _scope(request, APIKeyPermission.HARNESS_READ)
    if isinstance(scope, Status):
        return scope
    tasks = _service().list(
        organization_id=scope, owner_id=authenticated_user(request).id
    )
    return Status(200, [_task_out(task) for task in tasks])


@scheduled_task_router.post(
    "/scheduled-tasks/", response={201: ScheduledTaskOut, 409: dict, **_ERRORS}
)
async def create_scheduled_task(
    request: HttpRequest, payload: ScheduledTaskIn
) -> Answer[ScheduledTaskOut]:
    """Schedule a prompt in one of the caller's workspaces.

    A repeat with the same ``client_message_id`` creates nothing twice; 409
    ``message_already_sent`` when the task ran or was deleted since.
    """
    scope = _scope(request, APIKeyPermission.HARNESS_RUN, member=False)
    if isinstance(scope, Status):
        return scope

    async def create() -> Status[ScheduledTaskOut]:
        workspace_id = await _usable_workspace_id(request, scope, payload.workspace_id)
        task = await sync_to_async(_service().create)(
            organization_id=scope,
            owner_id=authenticated_user(request).id,
            workspace_id=workspace_id,
            values=payload.model_dump(exclude={"workspace_id", "client_message_id"}),
            client_message_id=payload.client_message_id,
        )
        return Status(201, _task_out(task))

    try:
        return await _guarded_async(create)
    except AuthenticationError as exc:
        return _invalid(exc)
    except ConflictError as exc:
        return Status(409, {"detail": exc.message, "code": exc.code})


@scheduled_task_router.get(
    "/scheduled-tasks/{task_id}/", response={200: ScheduledTaskOut, **_ERRORS}
)
def get_scheduled_task(
    request: HttpRequest, task_id: uuid.UUID
) -> Answer[ScheduledTaskOut]:
    """Return one of the caller's scheduled tasks."""
    scope = _scope(request, APIKeyPermission.HARNESS_READ)
    if isinstance(scope, Status):
        return scope
    owner_id = authenticated_user(request).id
    return _guarded(
        lambda: Status(
            200,
            _task_out(
                _service().get(task_id, organization_id=scope, owner_id=owner_id)
            ),
        )
    )


@scheduled_task_router.patch(
    "/scheduled-tasks/{task_id}/", response={200: ScheduledTaskOut, **_ERRORS}
)
async def patch_scheduled_task(
    request: HttpRequest, task_id: uuid.UUID, payload: ScheduledTaskPatchIn
) -> Answer[ScheduledTaskOut]:
    """Change one of the caller's scheduled tasks."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    caller = await _caller(request)
    if isinstance(caller, Status):
        return caller

    async def update() -> Status[ScheduledTaskOut]:
        task = await caller.task(task_id)
        workspace_id = (
            await _usable_workspace_id(
                request, caller.organization_id, payload.workspace_id
            )
            if payload.workspace_id is not None
            else None
        )
        updated = await sync_to_async(_service().update)(
            task,
            payload.model_dump(
                exclude_unset=True, exclude_none=True, exclude={"workspace_id"}
            ),
            workspace_id=workspace_id,
        )
        return Status(200, _task_out(updated))

    return await _guarded_async(update)


@scheduled_task_router.delete(
    "/scheduled-tasks/{task_id}/", response={204: None, **_ERRORS}
)
def delete_scheduled_task(request: HttpRequest, task_id: uuid.UUID) -> Answer[None]:
    """Delete one of the caller's scheduled tasks; its run history stays."""
    scope = _scope(request, APIKeyPermission.HARNESS_RUN)
    if isinstance(scope, Status):
        return scope
    owner_id = authenticated_user(request).id

    def delete() -> Status[None]:
        service = _service()
        service.delete(service.get(task_id, organization_id=scope, owner_id=owner_id))
        return Status(204, None)

    return _guarded(delete)


@scheduled_task_router.post(
    "/scheduled-tasks/{task_id}/run/", response={202: ScheduledTaskRunOut, **_ERRORS}
)
async def run_scheduled_task(
    request: HttpRequest, task_id: uuid.UUID
) -> Answer[ScheduledTaskRunOut]:
    """Run one of the caller's scheduled tasks now."""
    if not check_api_key_permission(request, APIKeyPermission.HARNESS_RUN):
        return api_key_permission_denied(APIKeyPermission.HARNESS_RUN.value)
    caller = await _caller(request)
    if isinstance(caller, Status):
        return caller

    async def run() -> Status[ScheduledTaskRunOut]:
        task = await caller.task(task_id)
        return Status(202, _run_out(await ScheduledRunLauncher().run_now(task)))

    return await _guarded_async(run)


@scheduled_task_router.get(
    "/scheduled-tasks/{task_id}/runs/",
    response={200: list[ScheduledTaskRunOut], **_ERRORS},
)
def list_scheduled_task_runs(
    request: HttpRequest, task_id: uuid.UUID
) -> Answer[list[ScheduledTaskRunOut]]:
    """List the runs of one of the caller's tasks, deleted tasks included."""
    scope = _scope(request, APIKeyPermission.HARNESS_READ)
    if isinstance(scope, Status):
        return scope
    owner_id = authenticated_user(request).id

    def runs() -> Status[list[ScheduledTaskRunOut]]:
        service = _service()
        task = service.get(
            task_id, organization_id=scope, owner_id=owner_id, include_deleted=True
        )
        return Status(200, [_run_out(run) for run in service.list_runs(task)])

    return _guarded(runs)
