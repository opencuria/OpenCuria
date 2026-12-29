"""Image definitions (recipes) and their per-runner builds."""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.runners.exceptions import (
    AdminRoleRequiredError,
    ImageRecipeNotFoundError,
    ImageRecipeValidationError,
)
from apps.runners.schemas.images import (
    ImageBuildJobCreateIn,
    ImageBuildJobListOut,
    ImageBuildJobOut,
    ImageBuildJobUpdateIn,
    ImageDefinitionCreateIn,
    ImageDefinitionDuplicateIn,
    ImageDefinitionOut,
    ImageDefinitionUpdateIn,
    RunnerBuildLogOut,
)
from apps.runners.services.composition import get_runner_service
from apps.runners.services.image_definitions import BuildKey, ImageDefinitionService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, ServiceError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .common import Answer
from .image_presenters import (
    build_job_to_list_out,
    build_job_to_out,
    image_definition_to_out,
)

image_definition_router = Router(tags=["image-definitions"])


#: HTTP status of each service error an image recipe endpoint answers.
_RECIPE_ERROR_STATUS: tuple[tuple[type[ServiceError], int], ...] = (
    (AdminRoleRequiredError, 403),
    (ImageRecipeNotFoundError, 404),
    (ImageRecipeValidationError, 400),
    (ConflictError, 409),
)
#: Service errors an image recipe endpoint maps to an HTTP status.
_IMAGE_RECIPE_ERRORS: tuple[type[ServiceError], ...] = tuple(
    kind for kind, _status in _RECIPE_ERROR_STATUS
)


def _image_definitions() -> ImageDefinitionService:
    """Return the recipe service over the runner image lifecycle."""
    return ImageDefinitionService(get_runner_service().image_lifecycle)


def _image_recipe_error(exc: ServiceError) -> Status[ErrorOut]:
    """Map an ``_IMAGE_RECIPE_ERRORS`` exception to its REST error response."""
    status = next(code for kind, code in _RECIPE_ERROR_STATUS if isinstance(exc, kind))
    return error_status(status, exc)


@image_definition_router.get(
    "/",
    response={200: list[ImageDefinitionOut], 403: ErrorOut},
    summary="List image definitions",
)
def list_image_definitions(request: HttpRequest) -> Answer[list[ImageDefinitionOut]]:
    """List the image recipes visible in the active organization."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_READ):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_READ.value)
    definitions = _image_definitions().list_visible(
        authenticated_user(request), get_organization_id(request)
    )
    return Status(200, [image_definition_to_out(d) for d in definitions])


@image_definition_router.post(
    "/",
    response={201: ImageDefinitionOut, 400: ErrorOut, 403: ErrorOut, 409: ErrorOut},
    summary="Create image definition",
)
def create_image_definition(
    request: HttpRequest, payload: ImageDefinitionCreateIn
) -> Answer[ImageDefinitionOut]:
    """Create an image recipe in the active organization."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_WRITE.value)
    try:
        definition = _image_definitions().create(
            authenticated_user(request), get_organization_id(request), payload
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(201, image_definition_to_out(definition))


@image_definition_router.post(
    "/{definition_id}/duplicate/",
    response={
        201: ImageDefinitionOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Duplicate an image definition into this organization",
)
def duplicate_image_definition(
    request: HttpRequest,
    definition_id: uuid.UUID,
    payload: ImageDefinitionDuplicateIn,
) -> Answer[ImageDefinitionOut]:
    """Copy a visible image recipe into the active organization."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_WRITE.value)
    try:
        copied = _image_definitions().duplicate(
            authenticated_user(request),
            get_organization_id(request),
            definition_id,
            payload.name,
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(201, image_definition_to_out(copied))


@image_definition_router.patch(
    "/{definition_id}/",
    response={
        200: ImageDefinitionOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
    },
    summary="Update image definition",
)
def update_image_definition(
    request: HttpRequest, definition_id: uuid.UUID, payload: ImageDefinitionUpdateIn
) -> Answer[ImageDefinitionOut]:
    """Change an image recipe of the active organization."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_WRITE.value)
    try:
        definition = _image_definitions().update(
            authenticated_user(request),
            get_organization_id(request),
            definition_id,
            payload,
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(200, image_definition_to_out(definition))


@image_definition_router.post(
    "/{definition_id}/activate/",
    response={200: ImageDefinitionOut, 404: ErrorOut, 403: ErrorOut, 409: ErrorOut},
    summary="Activate image definition",
)
async def activate_image_definition(
    request: HttpRequest, definition_id: uuid.UUID
) -> Answer[ImageDefinitionOut]:
    """Re-activate a deactivated definition."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_WRITE):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_WRITE.value)
    try:
        definition = await _image_definitions().activate(
            authenticated_user(request), get_organization_id(request), definition_id
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(200, await sync_to_async(image_definition_to_out)(definition))


@image_definition_router.get(
    "/{definition_id}/runner-builds/",
    response={200: list[ImageBuildJobListOut], 403: ErrorOut, 404: ErrorOut},
    summary="List runner builds for image definition",
)
def list_image_definition_runner_builds(
    request: HttpRequest, definition_id: uuid.UUID
) -> Answer[list[ImageBuildJobListOut]]:
    """List a recipe's builds, one per runner, without their logs."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_READ):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_READ.value)
    try:
        builds = _image_definitions().list_builds(
            authenticated_user(request), get_organization_id(request), definition_id
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(200, [build_job_to_list_out(b) for b in builds])


@image_definition_router.post(
    "/{definition_id}/runner-builds/",
    response={202: ImageBuildJobOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Assign runner and activate image definition",
)
async def create_image_definition_runner_build(
    request: HttpRequest, definition_id: uuid.UUID, payload: ImageBuildJobCreateIn
) -> Answer[ImageBuildJobOut]:
    """Assign a runner to a recipe and start its first build."""
    if not check_api_key_permission(
        request, APIKeyPermission.IMAGE_DEFINITIONS_MANAGE_RUNNERS
    ):
        return api_key_permission_denied(
            APIKeyPermission.IMAGE_DEFINITIONS_MANAGE_RUNNERS.value
        )
    try:
        build = await _image_definitions().create_build(
            authenticated_user(request),
            get_organization_id(request),
            BuildKey(definition_id, payload.runner_id),
            activate=payload.activate,
            message=payload.message,
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(202, build_job_to_out(build))


@image_definition_router.patch(
    "/{definition_id}/runner-builds/{runner_id}/",
    response={200: ImageBuildJobOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
    summary="Update runner build status",
)
async def update_image_definition_runner_build(
    request: HttpRequest,
    definition_id: uuid.UUID,
    runner_id: uuid.UUID,
    payload: ImageBuildJobUpdateIn,
) -> Answer[ImageBuildJobOut]:
    """Rebuild, activate or deactivate a recipe's build on one runner."""
    if not check_api_key_permission(
        request, APIKeyPermission.IMAGE_DEFINITIONS_MANAGE_RUNNERS
    ):
        return api_key_permission_denied(
            APIKeyPermission.IMAGE_DEFINITIONS_MANAGE_RUNNERS.value
        )
    try:
        build = await _image_definitions().update_build(
            authenticated_user(request),
            get_organization_id(request),
            BuildKey(definition_id, runner_id),
            payload.action,
            message=payload.message,
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(200, build_job_to_out(build))


@image_definition_router.get(
    "/{definition_id}/runner-builds/{runner_id}/log/",
    response={200: RunnerBuildLogOut, 404: ErrorOut, 403: ErrorOut},
    summary="Get runner build log",
)
def get_image_definition_runner_build_log(
    request: HttpRequest, definition_id: uuid.UUID, runner_id: uuid.UUID
) -> Answer[RunnerBuildLogOut]:
    """Return the log of a recipe's build on one runner."""
    if not check_api_key_permission(request, APIKeyPermission.IMAGE_DEFINITIONS_READ):
        return api_key_permission_denied(APIKeyPermission.IMAGE_DEFINITIONS_READ.value)
    try:
        build_log = _image_definitions().build_log(
            authenticated_user(request),
            get_organization_id(request),
            BuildKey(definition_id, runner_id),
        )
    except _IMAGE_RECIPE_ERRORS as exc:
        return _image_recipe_error(exc)
    return Status(200, RunnerBuildLogOut(build_log=build_log))
