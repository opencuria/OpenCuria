"""Workspace Git reads and mutations plus editor file reads and saves."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping

from django.http import HttpRequest
from ninja import Query, Router, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.runners.domain.git_validation import validate_commit_hash
from apps.runners.schemas.errors import RUNNER_CALL_ERRORS, git_error_to_response
from apps.runners.schemas.git import (
    EditorFileWriteIn,
    GitHistoryPage,
    GitHistoryQuery,
    GitOperationIn,
    GitRepoQuery,
)
from apps.runners.services.composition import get_runner_service
from common.api_errors import api_key_permission_denied
from common.request_context import get_organization_id
from common.schemas import ErrorOut
from common.workspace_sharing import WorkspaceAccess

from .common import get_workspace_with_async, validation_error

#: A runner answer relayed intact, or a service error.
RunnerResult = Mapping[str, object]
#: A git answer: the runner payload, a service error or the missing scope.
GitAnswer = Status[RunnerResult] | Status[ErrorOut] | Status[dict[str, str]]


def _git_result_to_response(result: RunnerResult) -> Status[RunnerResult]:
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


async def _relay(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    call: Callable[[], Awaitable[RunnerResult]],
) -> GitAnswer:
    """Relay the runner answer of *call* once the caller may use the workspace."""
    org_id = get_organization_id(request)
    try:
        await get_workspace_with_async(
            request, org_id, workspace_id, WorkspaceAccess.USE
        )
        return _git_result_to_response(await call())
    except RUNNER_CALL_ERRORS as exc:
        return git_error_to_response(exc)


#: Shared response map for the git endpoints. Runner payloads (success
#: and domain failures) pass through intact as plain ``dict`` so runner
#: keys (``snapshot``/``stderr``/``code``/``message``) are never stripped
#: by Ninja re-validation. Statuses that can carry *either* a runner
#: dict *or* a service-shaped ``ErrorOut`` (400/409/504) use a union so
#: both shapes validate: runner ``ok:false`` payloads stay intact while
#: service errors (timeout/offline/busy/validation) keep ``detail``/``code``.
_GIT_RESPONSES: dict[int, object] = {
    200: dict[str, object],
    400: dict[str, object] | ErrorOut,
    403: ErrorOut,
    404: ErrorOut,
    409: dict[str, object] | ErrorOut,
    502: ErrorOut,
    503: dict[str, object],
    504: dict[str, object] | ErrorOut,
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
) -> GitAnswer:
    """Read text through owner-scoped workspace access."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_READ.value)
    files = get_runner_service().file_transfer
    return await _relay(
        request,
        workspace_id,
        lambda: files.editor_file_operation(workspace_id, "read", {"path": path}),
    )


@git_router.put(
    "/{workspace_id}/files/content/",
    response=_GIT_RESPONSES,
    summary="Save editor text if its revision still matches",
)
async def save_editor_file_content(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: EditorFileWriteIn,
) -> GitAnswer:
    """Save complete text through owner-scoped workspace access."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_UPDATE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_UPDATE.value)
    files = get_runner_service().file_transfer
    return await _relay(
        request,
        workspace_id,
        lambda: files.editor_file_operation(
            workspace_id, "write", payload.model_dump()
        ),
    )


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
) -> GitAnswer:
    """Read an editor diff side with a token for stale-operation protection."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    return await _read(
        request,
        workspace_id,
        "file_content",
        repo_path,
        {"path": path, "revision": revision},
    )


@git_router.get(
    "/{workspace_id}/git/repos/",
    response=_GIT_RESPONSES,
    summary="List git repositories under /workspace",
)
async def git_repos(
    request: HttpRequest,
    workspace_id: uuid.UUID,
) -> GitAnswer:
    """Return the discovered repos (id/name/path/branch/head) for a workspace."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    git = get_runner_service().git_operations
    return await _relay(
        request,
        workspace_id,
        lambda: git.run_git_operation(workspace_id, "list_repos", args={}),
    )


@git_router.get(
    "/{workspace_id}/git/repo/",
    response=_GIT_RESPONSES,
    summary="Get per-repo git snapshot",
)
async def git_repo(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    repo_path: str,
) -> GitAnswer:
    """Return the full status, branches, remotes and recent history of one repo."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    return await _read(request, workspace_id, "repo_snapshot", repo_path, {})


async def _read(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    operation: str,
    repo_path: str,
    args: dict[str, object],
) -> GitAnswer:
    """Run a read of one repository after validating its path."""
    try:
        query = GitRepoQuery(repo_path=repo_path)
    except ValueError as exc:
        return validation_error(exc)
    git = get_runner_service().git_operations
    return await _relay(
        request,
        workspace_id,
        lambda: git.run_git_operation(
            workspace_id, operation, repo_path=query.repo_path, args=args
        ),
    )


@git_router.get(
    "/{workspace_id}/git/history/",
    response=_GIT_RESPONSES,
    summary="Get paged commit history for one repo",
)
async def git_history(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    repo_path: str,
    page: Query[GitHistoryPage],
) -> GitAnswer:
    """Return paged commits (plus has_more cursors) for one repository.

    Query params page the history (1..500 / skip>=0); ``branch``
    optionally filters to one branch.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    try:
        query = GitHistoryQuery(
            repo_path=repo_path,
            history_limit=page.history_limit,
            history_skip=page.history_skip,
            branch=page.branch,
        )
    except ValueError as exc:
        return validation_error(exc)
    args: dict[str, object] = {
        "history_limit": query.history_limit,
        "history_skip": query.history_skip,
    }
    if query.branch is not None:
        args["branch"] = query.branch
    return await _read(request, workspace_id, "repo_history", query.repo_path, args)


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
) -> GitAnswer:
    """Return full details (message, authors, file changes) for one commit."""
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_READ):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_READ.value)
    try:
        GitRepoQuery(repo_path=repo_path)
        commit = validate_commit_hash(commit_hash)
    except ValueError as exc:
        return validation_error(exc)
    return await _read(
        request, workspace_id, "commit_details", repo_path, {"commit": commit}
    )


@git_router.post(
    "/{workspace_id}/git/operation/",
    response=_GIT_RESPONSES,
    summary="Run a typed Git mutation",
)
async def git_operation(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: GitOperationIn,
) -> GitAnswer:
    """Run one Git mutation with ``workspaces:git_write`` permission.

    Commit identity comes from the authenticated account; the schema
    accepts only declared mutation fields, never ``author_*`` or free args.
    """
    if not check_api_key_permission(request, APIKeyPermission.WORKSPACES_GIT_WRITE):
        return api_key_permission_denied(APIKeyPermission.WORKSPACES_GIT_WRITE.value)
    git = get_runner_service().git_operations
    user = authenticated_user(request)
    return await _relay(
        request,
        workspace_id,
        lambda: git.run_git_operation(
            workspace_id,
            str(payload.operation),
            repo_path=payload.repo_path,
            args=payload.model_dump(
                exclude={"operation", "repo_path"},
                exclude_unset=True,
                exclude_none=True,
            ),
            user=user,
        ),
    )
