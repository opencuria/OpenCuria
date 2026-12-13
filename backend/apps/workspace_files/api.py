"""REST adapter: sign links to workspace files, Git file sides and uploads.

The bytes themselves move through :mod:`.realtime.file_links`, outside Django.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.workspace_files.services.files import (
    FileAccessError,
    GitFileSide,
    get_workspace_file_service,
)
from apps.workspace_files.services.tokens import UploadTarget
from apps.workspace_files.services.transfers import FileLinks
from common.api_errors import api_key_permission_denied
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .schemas import FileLinkOut, FileLinksIn, FileLinksOut, FileUploadIn, FileUploadOut

workspace_file_router = Router(tags=["workspace-files"])
_ERRORS = dict.fromkeys((400, 403, 404, 409, 413, 503), ErrorOut)

#: A signing answer: the body, a refusal, or the missing API key scope.
Answer = Status[FileLinksOut] | Status[ErrorOut] | Status[dict[str, str]]


def _refused(error: FileAccessError) -> Status[ErrorOut]:
    status = error.status if error.status in _ERRORS else 503
    return Status(status, ErrorOut(detail=error.message, code=error.code))


def _links_out(links: FileLinks) -> Status[FileLinksOut]:
    return Status(
        200,
        FileLinksOut(
            files=[FileLinkOut(**asdict(link)) for link in links.files],
            expires_at=links.expires_at,
        ),
    )


@workspace_file_router.post(
    "/{workspace_id}/files/links/",
    response={200: FileLinksOut, **_ERRORS},
    summary="Sign links to workspace files",
)
async def create_file_links(
    request: HttpRequest, workspace_id: uuid.UUID, payload: FileLinksIn
) -> Answer:
    """Describe paths and return signed URLs to stream, download or preview them."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    try:
        links = await get_workspace_file_service().links(
            workspace_id,
            payload.paths,
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except FileAccessError as exc:
        return _refused(exc)
    return _links_out(links)


@workspace_file_router.get(
    "/{workspace_id}/git/file-link/",
    response={200: FileLinksOut, **_ERRORS},
    summary="Sign a link to a file in a Git worktree, index or commit",
)
async def create_git_file_link(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    repo_path: str,
    path: str,
    revision: str = "index",
) -> Answer:
    """Return one link that streams the file as *revision* has it.

    ``revision`` is ``worktree``, ``index``, ``head`` or a commit hash. A
    side without the file is a link with ``error="file_not_found"``.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    try:
        links = await get_workspace_file_service().git_link(
            workspace_id,
            GitFileSide(repo_path=repo_path, path=path, revision=revision),
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except FileAccessError as exc:
        return _refused(exc)
    return _links_out(links)


@workspace_file_router.post(
    "/{workspace_id}/files/uploads/",
    response={200: FileUploadOut, **_ERRORS},
    summary="Sign the upload of one workspace file",
)
async def create_file_upload(
    request: HttpRequest, workspace_id: uuid.UUID, payload: FileUploadIn
) -> Status[FileUploadOut] | Status[ErrorOut] | Status[dict[str, str]]:
    """Return a URL that accepts exactly ``size`` bytes for the target file."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    try:
        link = await get_workspace_file_service().create_upload(
            workspace_id,
            UploadTarget(
                directory=payload.directory,
                filename=payload.filename,
                size=payload.size,
                conflict=payload.conflict,
            ),
            user=authenticated_user(request),
            organization_id=get_organization_id(request),
        )
    except FileAccessError as exc:
        return _refused(exc)
    return Status(
        200,
        FileUploadOut(
            upload_url=link.upload_url,
            expires_at=link.expires_at,
            max_bytes=link.max_bytes,
        ),
    )
