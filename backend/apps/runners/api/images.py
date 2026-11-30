"""Captured images, image artifacts from workspaces and image deletion."""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Schema, Status

from apps.accounts.api_auth import check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.organizations.services import OrganizationService
from apps.plugins.services import PluginService
from common.api_errors import api_key_permission_denied
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from ..exceptions import (
    RunnerOfflineError,
)
from ..schemas import (
    CapturedImageOut,
    CapturedImageUpdateIn,
    ImageArtifactCreateIn,
    ImageArtifactCreateOut,
    WorkspaceFromImageArtifactIn,
    WorkspaceFromImageArtifactOut,
)
from ..services import get_runner_service
from .common import (
    error_status,
    get_owned_workspace_async,
    require_org_membership_async,
)
from .image_presenters import (
    captured_image_to_out,
)

workspace_image_artifact_router = Router(tags=["image-artifacts"])


image_artifact_router = Router(tags=["image-artifacts"])


class ImageDeletionIn(Schema):
    target_type: str
    target_id: uuid.UUID
    mode: str = "deferred"
    fingerprint: str = ""


def _deletion_response(request, action, *args):
    from ..services.deletion import DeletionService

    if not check_api_key_permission(request, APIKeyPermission.IMAGES_DELETE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_DELETE.value)
    try:
        return getattr(DeletionService(), action)(
            request.user, get_organization_id(request), *args
        )
    except AuthenticationError as exc:
        return error_status(403, exc)
    except NotFoundError as exc:
        return error_status(404, exc)
    except ConflictError as exc:
        return error_status(409, exc)


@image_artifact_router.post(
    "/deletions/preview/",
    response={200: dict, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def preview_image_deletion(request: HttpRequest, payload: ImageDeletionIn):
    """Read-only structural cascade preview; no retirement or tasks."""
    return _deletion_response(
        request, "preview", payload.target_type, payload.target_id
    )


@image_artifact_router.post(
    "/deletions/", response={200: dict, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut}
)
def request_image_deletion(request: HttpRequest, payload: ImageDeletionIn):
    """Retire now and persist deferred or exact fingerprint-approved force intent."""
    return _deletion_response(
        request,
        "request",
        payload.target_type,
        payload.target_id,
        payload.mode,
        payload.fingerprint,
    )


@image_artifact_router.get(
    "/deletions/",
    response={200: list[dict], 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def list_image_deletions(request: HttpRequest):
    return _deletion_response(request, "list")


@image_artifact_router.post(
    "/deletions/{request_id}/cancel/",
    response={200: dict, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def cancel_image_deletion(request: HttpRequest, request_id: uuid.UUID):
    return _deletion_response(request, "cancel", request_id)


captured_image_router = Router(tags=["captured-images"])


def _captured_image_errors(exc: Exception):
    if isinstance(exc, NotFoundError):
        return error_status(404, exc)
    if isinstance(exc, RunnerOfflineError):
        return Status(409, ErrorOut(detail=str(exc), code="runner_offline"))
    if isinstance(exc, ConflictError):
        return error_status(409, exc)
    raise exc


@captured_image_router.get(
    "/",
    response={200: list[CapturedImageOut], 403: ErrorOut},
    summary="List the current user's captured images with versions",
)
def list_captured_images(request: HttpRequest):
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_READ):
        return api_key_permission_denied(APIKeyPermission.IMAGES_READ.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    from ..services.image_versions import ImageVersionService

    views = ImageVersionService().list_captured_images(request.user, org_id)
    return Status(200, [captured_image_to_out(view) for view in views])


@captured_image_router.patch(
    "/{captured_image_id}/",
    response={200: CapturedImageOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Rename a captured image",
)
def rename_captured_image(
    request: HttpRequest, captured_image_id: uuid.UUID, payload: CapturedImageUpdateIn
):
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_CREATE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_CREATE.value)
    org_id = get_organization_id(request)
    OrganizationService().require_membership(request.user, org_id)
    from ..services.image_versions import ImageVersionService

    try:
        view = ImageVersionService().rename_captured_image(
            request.user, org_id, captured_image_id, payload.name
        )
        return Status(200, captured_image_to_out(view))
    except (NotFoundError, ConflictError) as exc:
        return _captured_image_errors(exc)


@captured_image_router.post(
    "/{captured_image_id}/workspaces/",
    response={
        202: WorkspaceFromImageArtifactOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Create a workspace from the latest version of a captured image",
)
async def create_workspace_from_captured_image(
    request: HttpRequest,
    captured_image_id: uuid.UUID,
    payload: WorkspaceFromImageArtifactIn,
):
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_CLONE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_CLONE.value)
    if payload.plugin_ids and not check_api_key_permission(
        request, APIKeyPermission.PLUGINS_WRITE
    ):
        return api_key_permission_denied(APIKeyPermission.PLUGINS_WRITE.value)
    org_id = get_organization_id(request)
    await require_org_membership_async(request, org_id)
    from ..services.image_versions import ImageVersionService

    service = get_runner_service()
    try:
        latest = await sync_to_async(ImageVersionService().latest_captured_version)(
            request.user, org_id, captured_image_id
        )
        provisioning = service.workspace_provisioning
        workspace, task = await provisioning.create_workspace_from_image_artifact(
            image_artifact_id=latest.id,
            name=payload.name,
            credential_ids=payload.credential_ids,
            user=request.user,
            organization_id=org_id,
            plugin_ids=payload.plugin_ids,
        )
        plugin_ids = await sync_to_async(
            PluginService().list_workspace_plugin_ids_many
        )([workspace.id])
        return Status(
            202,
            WorkspaceFromImageArtifactOut(
                workspace_id=workspace.id,
                task_id=task.id,
                status=workspace.status,
                plugin_ids=plugin_ids[workspace.id],
            ),
        )
    except (NotFoundError, ConflictError) as exc:
        return _captured_image_errors(exc)


@workspace_image_artifact_router.post(
    "/{workspace_id}/image-artifacts/",
    response={202: ImageArtifactCreateOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Create an image artifact from a workspace",
)
async def create_workspace_image_artifact(
    request: HttpRequest, workspace_id: uuid.UUID, payload: ImageArtifactCreateIn
):
    """Create an image artifact from a workspace."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGES_CREATE):
        return api_key_permission_denied(APIKeyPermission.IMAGES_CREATE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        workspace, task = await service.image_lifecycle.create_image_artifact(
            workspace_id=workspace_id,
            name=payload.name,
            organization_id=org_id,
            captured_image_id=payload.captured_image_id,
            message=payload.message,
        )
        return Status(
            202, ImageArtifactCreateOut(task_id=task.id, workspace_id=workspace.id)
        )
    except ConflictError as e:
        return Status(409, ErrorOut(detail=e.message, code="conflict"))
    except NotFoundError as e:
        return Status(404, ErrorOut(detail=e.message, code="not_found"))
    except ValueError as e:
        return Status(404, ErrorOut(detail=str(e), code="not_found"))
