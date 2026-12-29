"""REST adapter for harness-generated commit subjects.

The harness owns model invocation; runners provides workspace authorization
and git execution. URL composition mounts this router under the existing
workspace git path without reversing that dependency direction.
"""

from __future__ import annotations

import uuid

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Schema, Status

from apps.accounts.api_auth import authenticated_user, check_api_key_permission
from apps.accounts.models import APIKeyPermission
from apps.harness.commit_messages.service import CommitMessageService
from apps.harness.providers.base import ProviderError
from apps.runners.schemas.errors import git_error_to_response
from apps.runners.schemas.git import GitRepoQuery
from apps.runners.services.composition import get_runner_service
from common.api_errors import api_key_permission_denied
from common.exceptions import ServiceError
from common.request_context import get_organization_id
from common.schemas import ErrorOut
from common.workspace_sharing import WorkspaceAccess

commit_message_router = Router(tags=["workspaces-git"])

#: Failures answered like other git calls (service, validation, runner,
#: transport and small-model errors); anything else is a server error.
_CALL_ERRORS = (ServiceError, ValueError, RuntimeError, OSError, ProviderError)


class GitCommitMessageIn(GitRepoQuery):
    """Body for POST /git/commit-message/ (small-model commit subject)."""


class GitCommitMessageOut(Schema):
    """Suggested commit subject for the selected repo."""

    message: str


@commit_message_router.post(
    "/{workspace_id}/git/commit-message/",
    response={
        200: GitCommitMessageOut,
        400: ErrorOut,
        403: ErrorOut,
        404: ErrorOut,
        409: ErrorOut,
        502: ErrorOut,
        504: ErrorOut,
    },
    summary="Suggest a commit subject with the small model",
)
async def git_commit_message(
    request: HttpRequest,
    workspace_id: uuid.UUID,
    payload: GitCommitMessageIn,
) -> Status[GitCommitMessageOut] | Status[ErrorOut] | Status[dict[str, str]]:
    """Suggest a commit subject for the staged (else all) changes of one repo.

    Requires ``workspaces:git_read`` (reads the diff) and ``harness:run``
    (prompts the organization's small model).
    """
    for permission in (
        APIKeyPermission.WORKSPACES_GIT_READ,
        APIKeyPermission.HARNESS_RUN,
    ):
        if not check_api_key_permission(request, permission):
            return api_key_permission_denied(permission.value)
    org_id = get_organization_id(request)
    user = authenticated_user(request)
    try:
        await sync_to_async(
            get_runner_service().workspace_access.get_workspace_for_user
        )(
            workspace_id,
            user=user,
            organization_id=org_id,
            access=WorkspaceAccess.USE,
        )
        message = await CommitMessageService().generate(
            workspace_id=workspace_id,
            repo_path=payload.repo_path,
            organization_id=org_id,
            user_id=user.id,
        )
        return Status(200, GitCommitMessageOut(message=message))
    except _CALL_ERRORS as exc:
        return git_error_to_response(exc)
