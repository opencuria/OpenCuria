"""Runner registration, QEMU settings, metrics, storage and lifecycle operations."""

from __future__ import annotations

import logging
import uuid

from asgiref.sync import sync_to_async
from django.conf import settings
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.services import OrganizationService
from apps.runners.exceptions import RunnerOfflineError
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
)
from apps.runners.services.composition import RunnerService, get_runner_service
from apps.runners.services.reply_routing import notify_runner_disconnected
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

runner_router = Router(tags=["runners"])
logger = logging.getLogger(__name__)


def _visible_vm_metrics(vm_metrics: dict | None, visible: set[str] | None):
    """Keep the per-VM metrics of *visible* workspaces (``None`` keeps all)."""
    if vm_metrics is None or visible is None:
        return vm_metrics
    return {key: value for key, value in vm_metrics.items() if key in visible}


def _require_admin_runner(user, org_id: uuid.UUID, runner_id: uuid.UUID) -> None:
    """Raise unless *user* administers *org_id* and the runner belongs to it."""
    OrganizationService().require_admin(user, org_id)
    runner = get_runner_service().runner_lifecycle.get_runner(runner_id)
    if runner.organization_id != org_id:
        raise NotFoundError("Runner", str(runner_id))


async def _end_runner_session(
    service: RunnerService, runner_id: uuid.UUID, sid: str
) -> None:
    """Close a revoked runner session; the database already fences it."""
    if not sid:
        return
    try:
        await service.runner_transport.disconnect(sid)
        await notify_runner_disconnected(str(runner_id))
    except Exception:
        logger.warning("Revoked runner session %s not closed", sid, exc_info=True)


@runner_router.get(
    "/", response={200: list[RunnerOut], 403: ErrorOut}, summary="List runners"
)
def list_runners(request: HttpRequest):
    """Return all runners for the user's active organization."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    org_id = get_organization_id(request)
    org_service = OrganizationService()
    org_service.require_membership(request.user, org_id)

    service = get_runner_service()
    return Status(200, service.runner_lifecycle.list_runners(organization_id=org_id))


@runner_router.post(
    "/", response={201: RunnerCreateOut, 403: ErrorOut}, summary="Register a new runner"
)
def create_runner(request: HttpRequest, payload: RunnerCreateIn):
    """
    Register a new runner. Requires admin role in the active organization.

    The token is shown only once — store it securely. The response also names
    the OpenCuria version the runner must install to match this control plane.
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    org_id = get_organization_id(request)
    org_service = OrganizationService()

    try:
        org = org_service.require_admin(request.user, org_id)
    except AuthenticationError as e:
        return error_status(403, e)

    runner, token = get_runner_service().runner_lifecycle.create_runner(
        name=payload.name, organization=org
    )

    return Status(
        201,
        RunnerCreateOut(
            id=runner.id,
            name=runner.name,
            api_token=token,
            control_plane_version=settings.OPENCURIA_VERSION,
        ),
    )


@runner_router.patch(
    "/{runner_id}/",
    response={
        200: RunnerOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Update runner QEMU settings",
)
def update_runner(request: HttpRequest, runner_id: uuid.UUID, payload: RunnerUpdateIn):
    """Update per-runner QEMU resource defaults and limits (admin only)."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        _require_admin_runner(request.user, org_id, runner_id)
        updated_fields = payload.model_dump(exclude_unset=True)
        updated = service.runner_lifecycle.update_runner_qemu_settings(
            runner_id, **updated_fields
        )
        return Status(200, updated)
    except AuthenticationError as e:
        return error_status(403, e)
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)
    except ValueError as e:
        return Status(400, ErrorOut(detail=str(e), code="validation_error"))
    except RuntimeError as e:
        return Status(409, ErrorOut(detail=str(e), code="runner_call_failed"))


@runner_router.post(
    "/{runner_id}/rotate-token/",
    response={200: RunnerCreateOut, 403: ErrorOut, 404: ErrorOut},
    summary="Replace a runner's API token",
)
async def rotate_runner_token(request: HttpRequest, runner_id: uuid.UUID):
    """Issue a new token, shown only once; the old token stops working now.

    The runner's current connection is closed, so the host stays offline until
    it is configured with the new token (admin only).
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await sync_to_async(_require_admin_runner)(request.user, org_id, runner_id)
        runner, token, previous_sid = await sync_to_async(
            service.runner_lifecycle.rotate_runner_token
        )(runner_id)
    except AuthenticationError as e:
        return error_status(403, e)
    except NotFoundError as e:
        return error_status(404, e)
    await _end_runner_session(service, runner.id, previous_sid)
    return Status(
        200,
        RunnerCreateOut(
            id=runner.id,
            name=runner.name,
            api_token=token,
            control_plane_version=settings.OPENCURIA_VERSION,
        ),
    )


@runner_router.delete(
    "/{runner_id}/",
    response={204: None, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Delete a runner that never hosted a workspace",
)
async def delete_runner(request: HttpRequest, runner_id: uuid.UUID):
    """Delete the runner with its images and revoke its token (admin only).

    Refused with 409 once the runner hosted a workspace, since deleting it
    would delete those workspaces' chats; rotate its token instead.
    """
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_WRITE):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_WRITE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await sync_to_async(_require_admin_runner)(request.user, org_id, runner_id)
        previous_sid = await sync_to_async(service.runner_lifecycle.delete_runner)(
            runner_id
        )
    except AuthenticationError as e:
        return error_status(403, e)
    except NotFoundError as e:
        return error_status(404, e)
    except ConflictError as e:
        return error_status(409, e)
    await _end_runner_session(service, runner_id, previous_sid)
    return Status(204, None)


@runner_router.get(
    "/{runner_id}/metrics/latest/",
    response={200: RunnerSystemMetricsOut | None, 403: ErrorOut, 404: ErrorOut},
    summary="Get latest system metrics for a runner",
)
def get_runner_metrics_latest(request: HttpRequest, runner_id: uuid.UUID):
    """Return the newest metrics snapshot of a runner, or null before the first."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    org_id = get_organization_id(request)
    org_service = OrganizationService()
    org_service.require_membership(request.user, org_id)

    service = get_runner_service()
    runner = service.runner_lifecycle.get_runner_or_none(runner_id)
    if runner is None or runner.organization_id != org_id:
        return Status(404, ErrorOut(detail="Runner not found", code="not_found"))

    metrics = service.runner_lifecycle.get_latest_runner_metrics(runner_id)
    if metrics is None:
        # A runner that never reported is normal, not an error to log.
        return Status(200, None)
    visible = service.runner_lifecycle.visible_vm_metric_ids(
        runner_id, organization_id=org_id, user=authenticated_user(request)
    )

    return Status(
        200,
        RunnerSystemMetricsOut(
            runner_id=metrics.runner_id,
            timestamp=metrics.timestamp,
            cpu_usage_percent=metrics.cpu_usage_percent,
            ram_used_bytes=metrics.ram_used_bytes,
            ram_total_bytes=metrics.ram_total_bytes,
            disk_used_bytes=metrics.disk_used_bytes,
            disk_total_bytes=metrics.disk_total_bytes,
            vm_metrics=_visible_vm_metrics(metrics.vm_metrics, visible),
        ),
    )


@runner_router.get(
    "/{runner_id}/metrics/history/",
    response={200: list[RunnerSystemMetricsOut], 403: ErrorOut, 404: ErrorOut},
    summary="Get system metrics history for a runner",
)
def get_runner_metrics_history(
    request: HttpRequest, runner_id: uuid.UUID, hours: int = 24
):
    """Return historical system metrics for a runner (default: last 24h)."""
    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    org_id = get_organization_id(request)
    org_service = OrganizationService()
    org_service.require_membership(request.user, org_id)

    service = get_runner_service()
    runner = service.runner_lifecycle.get_runner_or_none(runner_id)
    if runner is None or runner.organization_id != org_id:
        return Status(404, ErrorOut(detail="Runner not found", code="not_found"))

    metrics = service.runner_lifecycle.list_runner_metrics(runner_id, hours=hours)
    visible = service.runner_lifecycle.visible_vm_metric_ids(
        runner_id, organization_id=org_id, user=authenticated_user(request)
    )

    return Status(
        200,
        [
            RunnerSystemMetricsOut(
                runner_id=m.runner_id,
                timestamp=m.timestamp,
                cpu_usage_percent=m.cpu_usage_percent,
                ram_used_bytes=m.ram_used_bytes,
                ram_total_bytes=m.ram_total_bytes,
                disk_used_bytes=m.disk_used_bytes,
                disk_total_bytes=m.disk_total_bytes,
                vm_metrics=_visible_vm_metrics(m.vm_metrics, visible),
            )
            for m in metrics
        ],
    )


@runner_router.get(
    "/{runner_id}/storage/",
    response={200: RunnerStorageOut, 403: ErrorOut, 404: ErrorOut},
)
def runner_storage(request: HttpRequest, runner_id: uuid.UUID):
    """Actual cached runner storage graph, including freshness and unknown sizes."""
    from apps.runners.services.storage import StorageService

    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    try:
        return StorageService().detail(
            authenticated_user(request), get_organization_id(request), runner_id
        )
    except AuthenticationError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(404, exc)


@runner_router.post(
    "/{runner_id}/storage/refresh/",
    response={202: StorageRefreshOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
async def refresh_runner_storage(request: HttpRequest, runner_id: uuid.UUID):
    """Explicitly request a full inventory scan; cached GET never dispatches."""
    from apps.runners.services.storage import StorageService

    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    try:
        result = await StorageService().refresh(
            authenticated_user(request), get_organization_id(request), runner_id
        )
        return Status(202, result)
    except AuthenticationError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(404, exc)
    except RunnerOfflineError as exc:
        return Status(409, ErrorOut(detail=str(exc), code="runner_offline"))


@runner_router.get(
    "/operations/{operation_id}/",
    response={200: OperationSummaryOut, 403: ErrorOut, 404: ErrorOut},
)
async def inspect_lifecycle_operation(request: HttpRequest, operation_id: uuid.UUID):
    """Read fresh journal evidence, or explicit unknown when offline."""
    from apps.runners.services.disposition import DispositionService

    if not check_api_key_permission(request, APIKeyPermission.RUNNERS_READ):
        return api_key_permission_denied(APIKeyPermission.RUNNERS_READ.value)
    try:
        return await DispositionService().inspect(
            get_runner_service(),
            authenticated_user(request),
            get_organization_id(request),
            operation_id,
        )
    except AuthenticationError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(404, exc)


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
):
    """Reconcile, retry safe known failure, or admin acknowledge interruption."""
    from apps.runners.services.disposition import DispositionService

    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    try:
        if action == "retry":
            permission = await sync_to_async(DispositionService.retry_permission)(
                authenticated_user(request), get_organization_id(request), operation_id
            )
            if permission is None or not check_api_key_permission(request, permission):
                return Status(
                    403,
                    ErrorOut(
                        detail="Operation-specific lifecycle scope required",
                        code="forbidden",
                    ),
                )
        return await DispositionService().act(
            get_runner_service(),
            authenticated_user(request),
            get_organization_id(request),
            operation_id,
            action,
        )
    except AuthenticationError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(404, exc)
    except ConflictError as exc:
        return error_status(409, exc)
