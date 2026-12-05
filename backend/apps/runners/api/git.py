"""Workspace Git reads and mutations plus editor file reads and saves."""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.runners.domain.git_validation import validate_commit_hash
from apps.runners.schemas.errors import git_error_to_response
from apps.runners.schemas.git import (
    EditorFileWriteIn,
    GitHistoryQuery,
    GitOperationIn,
    GitRepoQuery,
)
from apps.runners.services.composition import get_runner_service
from common.api_errors import api_key_permission_denied
from common.request_context import get_organization_id
from common.schemas import ErrorOut

from .common import get_owned_workspace_async


def _git_result_to_response(result: dict):
    """Map a runner git result dict to (status, payload) for Ninja.

    All runner payloads pass through intact as plain ``dict`` (the
    response map uses ``dict``/union for 200/400/409/504, so Ninja never
    re-validates/strips runner keys). Success (``ok`` truthy) → 200.
    Runner domain failures (``ok: False``) map by code: ``conflict``
    → 409 with the runner payload intact (incl. fresh ``snapshot``);
    ``timeout`` → 504 with ``code``/``message`` intact;
    ``workspace_unreachable`` (guest transport refused or lost) → 503;
    everything else → 400 intact.
    """
    if not isinstance(result, dict):
        return Status(
            502,
            ErrorOut(
                detail="Git operation returned no result", code="runner_call_failed"
            ),
        )
    if result.get("ok"):
        return Status(200, result)
    code = str(result.get("code") or "")
    if code in {"conflict", "stale_document"}:
        return Status(409, result)
    if code == "timeout" or "timeout" in code:
        return Status(504, result)
    if code == "workspace_unreachable":
        return Status(503, result)
    return Status(400, result)


#: Shared response map for the git endpoints. Runner payloads (success
#: and domain failures) pass through intact as plain ``dict`` so runner
#: keys (``snapshot``/``stderr``/``code``/``message``) are never stripped
#: by Ninja re-validation. Statuses that can carry *either* a runner
#: dict *or* a service-shaped ``ErrorOut`` (400/409/504) use a union so
#: both shapes validate: runner ``ok:false`` payloads stay intact while
#: service errors (timeout/offline/busy/validation) keep ``detail``/``code``.
_GIT_RESPONSES: dict = {
    200: dict,
    400: dict | ErrorOut,
    403: ErrorOut,
    404: ErrorOut,
    409: dict | ErrorOut,
    502: ErrorOut,
    503: dict,
    504: dict | ErrorOut,
}


git_router = Router(tags=["workspaces-git"])


@git_router.get(
    "/{workspace_id}/files/content/",
    response=_GIT_RESPONSES,
    summary="Read complete editor text",
)
async def editor_file_content(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    path: str,
):
    """Read text through owner-scoped workspace access."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    org_id = get_organization_id(request)
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        result = await get_runner_service().file_transfer.editor_file_operation(
            workspace_id, "read", {"path": path}
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.put(
    "/{workspace_id}/files/content/",
    response=_GIT_RESPONSES,
    summary="Save editor text if its revision still matches",
)
async def save_editor_file_content(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: EditorFileWriteIn,
):
    """Save complete text through owner-scoped workspace access."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    org_id = get_organization_id(request)
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        result = await get_runner_service().file_transfer.editor_file_operation(
            workspace_id, "write", payload.model_dump()
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.get(
    "/{workspace_id}/git/file-content/",
    response=_GIT_RESPONSES,
    summary="Read complete text from an index, worktree, or commit",
)
async def git_file_content(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    repo_path: str,
    path: str,
    revision: str = "index",
):
    """Read an editor diff side with a token for stale-operation protection."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    org_id = get_organization_id(request)
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        query = GitRepoQuery(repo_path=repo_path)
        result = await get_runner_service().git_operations.run_git_operation(
            workspace_id,
            "file_content",
            repo_path=query.repo_path,
            args={"path": path, "revision": revision},
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.get(
    "/{workspace_id}/git/repos/",
    response=_GIT_RESPONSES,
    summary="List git repositories under /workspace",
)
async def git_repos(
    request: HttpRequest,
    workspace_id: uuid.UUID,
):
    """Return the discovered repos (id/name/path/branch/head) for a workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        result = await service.git_operations.run_git_operation(
            workspace_id,
            "list_repos",
            args={},
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.get(
    "/{workspace_id}/git/repo/",
    response=_GIT_RESPONSES,
    summary="Get per-repo git snapshot",
)
async def git_repo(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    repo_path: str,
):
    """Return the full status, branches, remotes and recent history of one repo."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    try:
        query = GitRepoQuery(repo_path=repo_path)
    except Exception as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        result = await service.git_operations.run_git_operation(
            workspace_id,
            "repo_snapshot",
            repo_path=query.repo_path,
            args={},
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.get(
    "/{workspace_id}/git/history/",
    response=_GIT_RESPONSES,
    summary="Get paged commit history for one repo",
)
async def git_history(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    repo_path: str,
    history_limit: int = 50,
    history_skip: int = 0,
    branch: str | None = None,
):
    """Return paged commits (plus has_more cursors) for one repository.

    Query params page the history (1..500 / skip>=0); ``branch``
    optionally filters to one branch.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    try:
        query = GitHistoryQuery(
            repo_path=repo_path,
            history_limit=history_limit,
            history_skip=history_skip,
            branch=branch,
        )
    except Exception as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        args: dict = {
            "history_limit": query.history_limit,
            "history_skip": query.history_skip,
        }
        if query.branch is not None:
            args["branch"] = query.branch
        result = await service.git_operations.run_git_operation(
            workspace_id,
            "repo_history",
            repo_path=query.repo_path,
            args=args,
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.get(
    "/{workspace_id}/git/commits/{commit_hash}/",
    response=_GIT_RESPONSES,
    summary="Get commit details",
)
async def git_commit_details(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    commit_hash: str,
    repo_path: str,
):
    """Return full details (message, authors, file changes) for one commit."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    try:
        query = GitRepoQuery(repo_path=repo_path)
    except Exception as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    try:
        commit = validate_commit_hash(commit_hash)
    except ValueError as exc:
        return Status(400, ErrorOut(detail=str(exc), code="validation_error"))
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        result = await service.git_operations.run_git_operation(
            workspace_id,
            "commit_details",
            repo_path=query.repo_path,
            args={"commit": commit},
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)


@git_router.post(
    "/{workspace_id}/git/operation/",
    response=_GIT_RESPONSES,
    summary="Run a typed Git mutation",
)
async def git_operation(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: GitOperationIn,
):
    """Run one Git mutation with ``workspaces:git_write`` permission.

    Commit identity comes from the authenticated account; the schema
    accepts only declared mutation fields, never ``author_*`` or free args.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_WRITE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_WRITE.value)
    org_id = get_organization_id(request)
    service = get_runner_service()
    try:
        await get_owned_workspace_async(request, org_id, workspace_id)
        result = await service.git_operations.run_git_operation(
            workspace_id,
            str(payload.operation),
            repo_path=payload.repo_path,
            args=payload.model_dump(
                exclude={"operation", "repo_path"},
                exclude_unset=True,
                exclude_none=True,
            ),
            user=authenticated_user(request),
        )
        return _git_result_to_response(result)
    except Exception as exc:
        return git_error_to_response(exc)
