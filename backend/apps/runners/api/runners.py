"""Runner registration, QEMU settings, metrics, storage and lifecycle operations."""

from __future__ import annotations

import uuid

import structlog
from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status
from pydantic import TypeAdapter

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission, User
from apps.accounts.services.admins import require_instance_admin
from apps.organizations.models import Organization
from apps.organizations.services.organizations import UNSET, OrganizationService, Unset
from apps.runners.domain.runner_update import RunnerUpdateStatus
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.models.runners import Runner, RunnerSystemMetrics
from apps.runners.schemas.runners import (
    OperationReconciledOut,
    OperationReleasedOut,
    OperationRetriedOut,
    OperationSummaryOut,
    RunnerCreateIn,
    RunnerCreateOut,
    RunnerOut,
    RunnerStorageOut,
    RunnerSystemMetricsOut,
    RunnerUpdateIn,
    StorageRefreshOut,
    VmMetricsOut,
)
from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.disposition import DispositionService, OperationInspection
from apps.runners.services.domains.runner_updates import RunnerUpdateService
from apps.runners.services.reply_routing import announce_runner
from apps.runners.services.runner_access import RunnerAccess
from apps.runners.services.storage import StorageService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut
from common.versions import installed_version

from .common import Answer, RawAnswer, service_error, validation_error

runner_router = Router(tags=["runners"])
logger = structlog.get_logger(__name__)

#: Per-VM counters as the metrics answer declares them.
_VM_METRICS: TypeAdapter[dict[str, VmMetricsOut]] = TypeAdapter(dict[str, VmMetricsOut])
#: A disposition outcome, one per action.
Disposition = OperationReconciledOut | OperationRetriedOut | OperationReleasedOut


def _metrics_out(
    sample: RunnerSystemMetrics, visible: set[str] | None
) -> RunnerSystemMetricsOut:
    """Present a metrics sample with the per-VM counters of *visible* workspaces.

    ``None`` keeps every VM's counters (the caller may see all workspaces).
    """
    vm_metrics = sample.vm_metrics
    if vm_metrics is not None and visible is not None:
        vm_metrics = {key: value for key, value in vm_metrics.items() if key in visible}
    return RunnerSystemMetricsOut(
        runner_id=sample.runner_id,
        timestamp=sample.timestamp,
        cpu_usage_percent=sample.cpu_usage_percent,
        ram_used_bytes=sample.ram_used_bytes,
        ram_total_bytes=sample.ram_total_bytes,
        disk_used_bytes=sample.disk_used_bytes,
        disk_total_bytes=sample.disk_total_bytes,
        vm_metrics=None
        if vm_metrics is None
        else _VM_METRICS.validate_python(vm_metrics),
    )


def _member_runner(request: HttpRequest, runner_id: uuid.UUID) -> Runner | None:
    """Return a runner serving the caller's active organization, if it is one."""
    org_id = get_organization_id(request)
    OrganizationService().require_membership(authenticated_user(request), org_id)
    try:
        return RunnerAccess.visible(authenticated_user(request), org_id, runner_id)
    except NotFoundError:
        return None


def _runner_missing() -> Status[ErrorOut]:
    """Answer a runner outside the caller's organization like a missing one."""
    return Status(404, ErrorOut(detail="Runner not found", code="not_found"))


def _visible_vm_ids(request: HttpRequest, runner: Runner) -> set[str] | None:
    """Return the workspace ids whose VM counters the caller may see."""
    return get_runner_service().runner_lifecycle.visible_vm_metric_ids(
        runner,
        organization_id=get_organization_id(request),
        user=authenticated_user(request),
    )


def _require_admin_runner(user: User, org_id: uuid.UUID, runner_id: uuid.UUID) -> None:
    """Raise unless *user*, acting in *org_id*, manages the runner.

    Org admins manage their organization's runners, instance admins the
    instance runners.
    """
    RunnerAccess.managed(user, org_id, runner_id)


async def _require_admin_runner_async(
    request: HttpRequest, runner_id: uuid.UUID
) -> None:
    """Raise unless the caller manages the runner."""
    await sync_to_async(_require_admin_runner)(
        authenticated_user(request), get_organization_id(request), runner_id
    )


def _runner_owner(
    user: User, org_id: uuid.UUID, *, instance: bool
) -> Organization | None:
    """Return the organization a new or moved runner belongs to (instance: None).

    Instance runners need an instance admin; organization runners an admin of
    the active organization.
    """
    organizations = OrganizationService()
    if instance:
        organizations.require_membership(user, org_id)
        require_instance_admin(user)
        return None
    return organizations.require_admin(user, org_id)


def _created(runner: Runner, token: str) -> RunnerCreateOut:
    """Present a runner with its one-time API token and the version to install."""
    version = installed_version()
    return RunnerCreateOut(
        id=runner.id,
        name=runner.name,
        api_token=token,
        control_plane_version="" if version.is_development else str(version),
    )


def _update_out(status: RunnerUpdateStatus) -> dict[str, object]:
    return {
        "available": status.available,
        "state": status.state,
        "target": status.target,
        "reason": status.reason,
        "too_old": status.too_old,
        "can_update": status.can_update,
        "auto_update": status.auto_update,
    }


def _runner_out(runner: Runner, *, managed: bool) -> RunnerOut:
    """Present a runner; its update is for those who manage it."""
    status = RunnerUpdateService.status(runner)
    return RunnerOut.model_validate(
        {
            **{
                name: getattr(runner, name)
                for name in RunnerOut.model_fields
                if name not in {"version", "update"}
            },
            "version": runner.version or None,
            "update": _update_out(status) if managed else None,
        }
    )


async def _end_runner_session(
    service: RunnerService, runner_id: uuid.UUID, sid: str
) -> None:
    """Close a revoked runner session; the database already fences it.

    The token change is committed and its answer carries the one-time token,
    so a failure to close the old session is logged and never fails the route.
    """
    if not sid:
        return
    try:
        await service.runner_transport.disconnect(sid)
        await announce_runner(str(runner_id))
    except Exception:
        logger.warning(
            "revoked_runner_session_not_closed",
            sid=sid,
            exc_info=True,
            secret_safe=True,
        )


@runner_router.get(
    "/", response={200: list[RunnerOut], 403: ErrorOut}, summary="List runners"
)
def list_runners(request: HttpRequest) -> Answer[list[RunnerOut]]:
    """Return the active organization's runners and the instance runners."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    OrganizationService().require_membership(user, org_id)
    runners = get_runner_service().runner_lifecycle.list_runners(organization_id=org_id)
    managed = RunnerAccess.managed_among(user, org_id, runners)
    return Status(
        200, [_runner_out(runner, managed=runner.id in managed) for runner in runners]
    )


@runner_router.post(
    "/", response={201: RunnerCreateOut, 403: ErrorOut}, summary="Register a new runner"
)
def create_runner(
    request: HttpRequest, payload: RunnerCreateIn
) -> Answer[RunnerCreateOut]:
    """
    Register a new runner of the active organization (admin role required).

    With ``instance`` it is an instance runner serving every organization,
    which only instance admins register. The token is shown only once — store
    it securely. The response also names the OpenCuria version the runner must
    install to match this control plane.
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    org_id = get_organization_id(request)
    try:
        org = _runner_owner(
            authenticated_user(request), org_id, instance=payload.instance
        )
    except AuthenticationError as e:
        return service_error(e)
    runner, token = get_runner_service().runner_lifecycle.create_runner(
        name=payload.name, organization=org
    )
    return Status(201, _created(runner, token))


@runner_router.patch(
    "/{runner_id}/",
    response={
        200: RunnerOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Update runner settings",
)
def update_runner(
    request: HttpRequest, runner_id: uuid.UUID, payload: RunnerUpdateIn
) -> Answer[RunnerOut]:
    """Update per-runner QEMU resource defaults and limits (admin only).

    ``auto_update`` lets the runner update by itself. ``instance`` hands the
    runner to the instance or to the active organization; only instance admins
    do that.
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    service = get_runner_service()
    try:
        runner = RunnerAccess.managed(user, org_id, runner_id)
        updated_fields = payload.model_dump(exclude_unset=True)
        instance = updated_fields.pop("instance", None)
        auto_update = updated_fields.pop("auto_update", None)
        owner: Organization | Unset | None = UNSET
        if instance is not None and instance != runner.is_instance_runner:
            owner = _runner_owner(user, org_id, instance=instance)
        updated = service.runner_lifecycle.update_runner(
            runner_id, updated_fields, organization=owner, auto_update=auto_update
        )
        managed = RunnerAccess.can_manage(user, org_id, updated)
        return Status(200, _runner_out(updated, managed=managed))
    except (AuthenticationError, NotFoundError, ConflictError) as e:
        return service_error(e)
    except ValueError as e:
        return validation_error(e)
    except RuntimeError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_call_failed"))


@runner_router.post(
    "/{runner_id}/update/",
    response={202: RunnerOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Update a runner to the version of this backend",
)
async def start_runner_update(
    request: HttpRequest, runner_id: uuid.UUID
) -> Answer[RunnerOut]:
    """Let the runner update itself, always to exactly the backend's version.

    Whoever manages the runner may do that. The runner fetches and verifies the
    release by itself; workspaces and agents go on. ``update.state`` tells how
    it goes. Repeating the call while an update is under way changes nothing.
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    try:
        await _require_admin_runner_async(request, runner_id)
        runner = await get_runner_service().runner_updates.start(runner_id)
    except RunnerOfflineError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_offline"))
    except (AuthenticationError, NotFoundError, ConflictError) as e:
        return service_error(e)
    return Status(202, _runner_out(runner, managed=True))


@runner_router.post(
    "/{runner_id}/rotate-token/",
    response={200: RunnerCreateOut, 403: ErrorOut, 404: ErrorOut},
    summary="Replace a runner's API token",
)
async def rotate_runner_token(
    request: HttpRequest, runner_id: uuid.UUID
) -> Answer[RunnerCreateOut]:
    """Issue a new token, shown only once; the old token stops working now.

    The runner's current connection is closed, so the host stays offline until
    it is configured with the new token (admin only).
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    service = get_runner_service()
    try:
        await _require_admin_runner_async(request, runner_id)
        runner, token, previous_sid = await sync_to_async(
            service.runner_lifecycle.rotate_runner_token
        )(runner_id)
    except (AuthenticationError, NotFoundError) as e:
        return service_error(e)
    await _end_runner_session(service, runner.id, previous_sid)
    return Status(200, _created(runner, token))


@runner_router.delete(
    "/{runner_id}/",
    response={204: None, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Delete a runner that never hosted a workspace",
)
async def delete_runner(request: HttpRequest, runner_id: uuid.UUID) -> Answer[None]:
    """Delete the runner with its images and revoke its token (admin only).

    Refused with 409 once the runner hosted a workspace, since deleting it
    would delete those workspaces' chats; rotate its token instead.
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    service = get_runner_service()
    try:
        await _require_admin_runner_async(request, runner_id)
        previous_sid = await sync_to_async(service.runner_lifecycle.delete_runner)(
            runner_id
        )
    except (AuthenticationError, NotFoundError, ConflictError) as e:
        return service_error(e)
    await _end_runner_session(service, runner_id, previous_sid)
    return Status(204, None)


@runner_router.get(
    "/{runner_id}/metrics/latest/",
    response={200: RunnerSystemMetricsOut | None, 403: ErrorOut, 404: ErrorOut},
    summary="Get latest system metrics for a runner",
)
def get_runner_metrics_latest(
    request: HttpRequest, runner_id: uuid.UUID
) -> Answer[RunnerSystemMetricsOut | None]:
    """Return the newest metrics snapshot of a runner, or null before the first."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    runner = _member_runner(request, runner_id)
    if runner is None:
        return _runner_missing()
    metrics = get_runner_service().runner_lifecycle.get_latest_runner_metrics(runner_id)
    if metrics is None:
        # A runner that never reported is normal, not an error to log.
        return Status(200, None)
    return Status(200, _metrics_out(metrics, _visible_vm_ids(request, runner)))


@runner_router.get(
    "/{runner_id}/metrics/history/",
    response={200: list[RunnerSystemMetricsOut], 403: ErrorOut, 404: ErrorOut},
    summary="Get system metrics history for a runner",
)
def get_runner_metrics_history(
    request: HttpRequest, runner_id: uuid.UUID, hours: int = 24
) -> Answer[list[RunnerSystemMetricsOut]]:
    """Return historical system metrics for a runner (default: last 24h)."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    runner = _member_runner(request, runner_id)
    if runner is None:
        return _runner_missing()
    metrics = get_runner_service().runner_lifecycle.list_runner_metrics(
        runner_id, hours=hours
    )
    visible = _visible_vm_ids(request, runner)
    return Status(200, [_metrics_out(sample, visible) for sample in metrics])


@runner_router.get(
    "/{runner_id}/storage/",
    response={200: RunnerStorageOut, 403: ErrorOut, 404: ErrorOut},
)
def runner_storage(
    request: HttpRequest, runner_id: uuid.UUID
) -> RawAnswer[RunnerStorageOut]:
    """Actual cached runner storage graph, including freshness and unknown sizes."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    try:
        return StorageService().detail(
            authenticated_user(request), get_organization_id(request), runner_id
        )
    except (AuthenticationError, NotFoundError) as exc:
        return service_error(exc)


@runner_router.post(
    "/{runner_id}/storage/refresh/",
    response={202: StorageRefreshOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
async def refresh_runner_storage(
    request: HttpRequest, runner_id: uuid.UUID
) -> Answer[dict[str, object]]:
    """Explicitly request a full inventory scan; cached GET never dispatches."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    try:
        result = await StorageService().refresh(
            authenticated_user(request), get_organization_id(request), runner_id
        )
        return Status(202, result)
    except (AuthenticationError, NotFoundError) as exc:
        return service_error(exc)
    except RunnerOfflineError as exc:
        return Status(409, ErrorOut(detail=str(exc), code="runner_offline"))


@runner_router.get(
    "/operations/{operation_id}/",
    response={200: OperationSummaryOut, 403: ErrorOut, 404: ErrorOut},
)
async def inspect_lifecycle_operation(
    request: HttpRequest, operation_id: uuid.UUID
) -> RawAnswer[OperationInspection]:
    """Read fresh journal evidence, or explicit unknown when offline."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    try:
        return await DispositionService().inspect(
            get_runner_service(),
            authenticated_user(request),
            get_organization_id(request),
            operation_id,
        )
    except (AuthenticationError, NotFoundError) as exc:
        return service_error(exc)


async def _retry_scope_missing(
    request: HttpRequest, operation_id: uuid.UUID
) -> Status[ErrorOut] | None:
    """Refuse a retry unless the key holds the operation's own lifecycle scope."""
    permission = await sync_to_async(DispositionService.retry_permission)(
        authenticated_user(request), get_organization_id(request), operation_id
    )
    if permission is None or not check_api_key_permission(request, permission):
        return Status(
            403,
            ErrorOut(
                detail="Operation-specific lifecycle scope required", code="forbidden"
            ),
        )
    return None


@runner_router.post(
    "/operations/{operation_id}/{action}/",
    response={
        200: OperationReconciledOut | OperationRetriedOut | OperationReleasedOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
)
async def dispose_lifecycle_operation(
    request: HttpRequest, operation_id: uuid.UUID, action: str
) -> RawAnswer[Disposition]:
    """Reconcile, retry safe known failure, or admin acknowledge interruption."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    try:
        if action == "retry":
            refused = await _retry_scope_missing(request, operation_id)
            if refused is not None:
                return refused
        return await DispositionService().act(
            get_runner_service(),
            authenticated_user(request),
            get_organization_id(request),
            operation_id,
            action,
        )
    except (AuthenticationError, NotFoundError, ConflictError) as exc:
        return service_error(exc)
