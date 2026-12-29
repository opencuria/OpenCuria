"""REST API for the apps agents published to the signed-in user.

Publishing happens through the ``app_publish`` MCP tool; clients list apps,
fetch a version's install manifest and download its content-addressed files,
and open gateway sessions that route a running app to its workspace backends.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import IO, TypeVar

from django.http import HttpRequest, StreamingHttpResponse
from ninja import Router, Status

from apps.accounts.api_auth import (
    authenticated_user,
    check_api_key_permission,
    entry_grant,
)
from apps.accounts.models import APIKeyPermission
from apps.mobile_apps.services.backends import AppBackendService
from apps.mobile_apps.services.published_apps import AppListing, AppManifest, AppService
from apps.organizations.services.organizations import OrganizationService
from common.api_errors import api_key_permission_denied, error_status
from common.exceptions import ConflictError, NotFoundError
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .gateway_protocol import BACKEND_DOMAIN
from .models import AppVersion
from .schemas import (
    AppAssetOut,
    AppDetailOut,
    AppFileOut,
    AppGatewaySessionOut,
    AppManifestOut,
    AppOut,
    AppVersionOut,
)

app_router = Router(tags=["apps"])

#: Version files never change; devices may cache them for good.
IMMUTABLE_CACHE = "private, max-age=31536000, immutable"
#: Read size when streaming a version file to a device.
FILE_CHUNK_BYTES = 256 * 1024


async def _file_chunks(handle: IO[bytes]) -> AsyncIterator[bytes]:
    """Stream an open file without blocking the event loop.

    Under ASGI Django buffers a synchronous iterator (such as a
    ``FileResponse``) completely before sending it; bundles reach 100 MiB.
    """
    try:
        while chunk := await asyncio.to_thread(handle.read, FILE_CHUNK_BYTES):
            yield chunk
    finally:
        await asyncio.to_thread(handle.close)


def _service() -> AppService:
    return AppService()


_Body = TypeVar("_Body")
#: A refused request: missing API key permission or no membership.
Refusal = Status[dict[str, str]] | Status[ErrorOut]
Answer = Status[_Body] | Refusal


@dataclass(frozen=True)
class _Owner:
    """The organization and member a request acts for."""

    organization_id: uuid.UUID
    user_id: int


def _owner(request: HttpRequest, permission: APIKeyPermission) -> _Owner | Refusal:
    """Return who the request acts for, or the answer that refuses it."""
    if not check_api_key_permission(request, permission):
        return api_key_permission_denied(permission.value)
    user = authenticated_user(request)
    try:
        org_id = get_organization_id(request)
        OrganizationService().require_membership(user, org_id)
    except NotFoundError as exc:
        return error_status(404, exc)
    return _Owner(org_id, user.id)


def _version_out(listing: AppListing, version: AppVersion) -> AppVersionOut:
    return AppVersionOut(
        id=version.id,
        number=version.number,
        version_name=version.version_name,
        sdk_version=version.sdk_version,
        notes=version.notes,
        created_at=version.created_at,
        icon_sha256=version.icon_id,
        platforms=listing.platforms(version),
    )


def _app_fields(listing: AppListing) -> dict[str, object]:
    app, latest = listing.app, listing.latest
    return {
        "id": app.id,
        "name": app.name,
        "slug": app.slug,
        "workspace_id": app.workspace_id,
        "workspace_name": app.workspace.name if app.workspace else "",
        "created_at": app.created_at,
        "updated_at": app.updated_at,
        "latest_version": _version_out(listing, latest) if latest else None,
    }


def _manifest_out(manifest: AppManifest) -> AppManifestOut:
    version, icon = manifest.version, manifest.version.icon
    return AppManifestOut(
        app_id=manifest.app.id,
        version_id=version.id,
        number=version.number,
        name=manifest.app.name,
        slug=manifest.app.slug,
        version_name=version.version_name,
        sdk_version=version.sdk_version,
        platform=manifest.platform,
        expo_config=version.expo_config,
        bundle=AppFileOut(**manifest.bundle.__dict__),
        assets=[AppAssetOut(**asset.__dict__) for asset in manifest.assets],
        icon=(
            AppFileOut(sha256=icon.sha256, md5=icon.md5, size=icon.size)
            if icon
            else None
        ),
        created_at=version.created_at,
    )


@app_router.get("/", response={200: list[AppOut], 403: ErrorOut, 404: ErrorOut})
def list_apps(request: HttpRequest) -> Answer[list[AppOut]]:
    """Apps agents published to the signed-in user, newest activity first."""
    owner = _owner(request, APIKeyPermission.HARNESS_READ)
    if isinstance(owner, Status):
        return owner
    listings = _service().list_apps(
        organization_id=owner.organization_id, owner_id=owner.user_id
    )
    return Status(
        200, [AppOut.model_validate(_app_fields(listing)) for listing in listings]
    )


@app_router.get(
    "/{app_id}/", response={200: AppDetailOut, 403: ErrorOut, 404: ErrorOut}
)
def get_app(request: HttpRequest, app_id: uuid.UUID) -> Answer[AppDetailOut]:
    """One app with its retained versions."""
    owner = _owner(request, APIKeyPermission.HARNESS_READ)
    if isinstance(owner, Status):
        return owner
    try:
        listing = _service().app_detail(
            app_id, organization_id=owner.organization_id, owner_id=owner.user_id
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    versions = [_version_out(listing, version) for version in listing.versions]
    return Status(
        200, AppDetailOut.model_validate({**_app_fields(listing), "versions": versions})
    )


@app_router.delete("/{app_id}/", response={204: None, 403: ErrorOut, 404: ErrorOut})
def delete_app(request: HttpRequest, app_id: uuid.UUID) -> Answer[None]:
    """Delete an app from the server; installed copies stay on devices."""
    owner = _owner(request, APIKeyPermission.HARNESS_RUN)
    if isinstance(owner, Status):
        return owner
    try:
        _service().delete_app(
            app_id, organization_id=owner.organization_id, owner_id=owner.user_id
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    return Status(204, None)


@app_router.post(
    "/{app_id}/gateway-session/",
    response={200: AppGatewaySessionOut, 403: ErrorOut, 404: ErrorOut, 409: ErrorOut},
)
def create_gateway_session(
    request: HttpRequest, app_id: uuid.UUID
) -> Answer[AppGatewaySessionOut]:
    """Token that lets the running app reach processes of its workspace.

    The app calls ``http://<process>.opencuria.local``; the OpenCuria app
    forwards those requests through the gateway with this token. Opening a
    backend can start its process and resume a stopped workspace.
    """
    owner = _owner(request, APIKeyPermission.WORKSPACES_PROCESSES_RUN)
    if isinstance(owner, Status):
        return owner
    try:
        session = AppBackendService().issue_session(
            app_id, organization_id=owner.organization_id, entry=entry_grant(request)
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    except ConflictError as exc:
        return error_status(409, exc)
    return Status(
        200,
        AppGatewaySessionOut(
            path=session.path,
            token=session.token,
            expires_at=session.expires_at,
            domain=BACKEND_DOMAIN,
        ),
    )


@app_router.get(
    "/{app_id}/versions/{version_id}/manifest/",
    response={200: AppManifestOut, 400: ErrorOut, 403: ErrorOut, 404: ErrorOut},
)
def get_manifest(
    request: HttpRequest, app_id: uuid.UUID, version_id: uuid.UUID, platform: str
) -> Answer[AppManifestOut]:
    """Install manifest of a version for ``platform`` (``android`` or ``ios``)."""
    owner = _owner(request, APIKeyPermission.HARNESS_READ)
    if isinstance(owner, Status):
        return owner
    try:
        manifest = _service().manifest(
            app_id,
            version_id,
            platform,
            organization_id=owner.organization_id,
            owner_id=owner.user_id,
        )
    except NotFoundError as exc:
        return error_status(404, exc)
    except ValueError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    return Status(200, _manifest_out(manifest))


@app_router.get(
    "/{app_id}/versions/{version_id}/files/{sha256}/",
    response={403: ErrorOut, 404: ErrorOut},
)
def download_file(
    request: HttpRequest, app_id: uuid.UUID, version_id: uuid.UUID, sha256: str
) -> StreamingHttpResponse | Refusal:
    """Download a bundle, asset or icon of a version by its SHA-256."""
    owner = _owner(request, APIKeyPermission.HARNESS_READ)
    if isinstance(owner, Status):
        return owner
    try:
        blob = _service().open_file(
            app_id,
            version_id,
            sha256.lower(),
            organization_id=owner.organization_id,
            owner_id=owner.user_id,
        )
        handle = blob.file.open("rb")
    except NotFoundError as exc:
        return error_status(404, exc)
    except FileNotFoundError:
        return Status(404, ErrorOut(detail="App file not found", code="not_found"))
    response = StreamingHttpResponse(
        _file_chunks(handle), content_type="application/octet-stream"
    )
    response["Content-Length"] = str(blob.size)
    response["Cache-Control"] = IMMUTABLE_CACHE
    response["ETag"] = f'"{blob.sha256}"'
    return response
