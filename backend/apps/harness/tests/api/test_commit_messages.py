"""Error answers of the commit-subject endpoint."""

from __future__ import annotations

import json

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.providers.base import ProviderError
from apps.runners.exceptions import RunnerOfflineError
from apps.runners.models.workspaces import Workspace
from common.exceptions import ConflictError
from common.utils import hash_token

TOKEN = "commit-message-errors-key"


class _FailingService:
    """Commit service double whose generation raises *error*."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def generate(self, **_request: object) -> str:
        raise self.error


def _post(workspace: Workspace) -> object:
    APIKey.objects.create(
        user=workspace.created_by,
        name="commit-message-errors",
        key_hash=hash_token(TOKEN),
        key_prefix=TOKEN[:12],
        permissions=[
            APIKeyPermission.WORKSPACES_GIT_READ.value,
            APIKeyPermission.HARNESS_RUN.value,
        ],
    )
    return Client().post(
        f"/api/v1/workspaces/{workspace.id}/git/commit-message/",
        data=json.dumps({"repo_path": "/workspace/repo"}),
        content_type="application/json",
        HTTP_X_API_KEY=TOKEN,
        HTTP_X_ORGANIZATION_ID=str(workspace.runner.organization_id),
    )


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (ConflictError("no changes", code="no_changes"), 409, "no_changes"),
        (RunnerOfflineError("runner-1"), 409, "runner_offline"),
        (ProviderError("model unavailable"), 502, "runner_call_failed"),
        (TimeoutError("timed out"), 502, "runner_call_failed"),
    ],
)
def test_known_failures_answer_like_git_calls(
    harness_workspace, monkeypatch, error, status, code
):
    monkeypatch.setattr(
        "apps.harness.api.commit_messages.CommitMessageService",
        lambda: _FailingService(error),
    )
    response = _post(harness_workspace)
    assert response.status_code == status
    assert response.json()["code"] == code


def test_unexpected_errors_are_server_errors_not_relayed(
    harness_workspace, monkeypatch
):
    """A bug surfaces as a server error instead of a 502 echoing its text."""
    monkeypatch.setattr(
        "apps.harness.api.commit_messages.CommitMessageService",
        lambda: _FailingService(TypeError("internal detail")),
    )
    with pytest.raises(TypeError, match="internal detail"):
        _post(harness_workspace)
