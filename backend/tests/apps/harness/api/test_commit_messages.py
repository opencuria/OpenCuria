"""Commit-subject endpoint: scopes, ownership, error answers."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from django.test import Client

from apps.accounts.models import APIKey, APIKeyPermission
from apps.harness.api import commit_messages as commit_messages_api
from apps.harness.providers.base import ProviderError
from apps.runners.exceptions import RunnerOfflineError, RunnerTimeoutError
from apps.runners.models.workspaces import Workspace
from common.exceptions import ConflictError, NotFoundError
from common.utils import hash_token
from tests.apps.runners.factories import api_client, create_member, create_org
from tests.support.routes import served_by

served = served_by(commit_messages_api)
TOKEN = "commit-message-errors-key"
COMMIT_MESSAGE = [
    APIKeyPermission.WORKSPACES_GIT_READ,
    APIKeyPermission.HARNESS_RUN,
]


class _FailingService:
    """Commit service double whose generation raises *error*."""

    def __init__(self, error: Exception) -> None:
        self.error = error

    async def generate(self, **_request: object) -> str:
        raise self.error


def _post(workspace: Workspace):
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


@pytest.fixture
def generate(monkeypatch) -> AsyncMock:
    """The commit suggestion service behind POST /git/commit-message/."""
    generate = AsyncMock(return_value="feat: add login")
    monkeypatch.setattr(
        commit_messages_api,
        "CommitMessageService",
        lambda: SimpleNamespace(generate=generate),
    )
    return generate


def _suggest(client: Client, workspace: Workspace, repo_path: str = "/workspace/repo"):
    return client.post(
        f"/api/v1/workspaces/{workspace.id}/git/commit-message/",
        data=json.dumps({"repo_path": repo_path}),
        content_type="application/json",
    )


def test_commit_message_is_generated_for_the_owner(api_setup: dict[str, Any], generate):
    owner, organization = api_setup["owner"], api_setup["org"]
    workspace = api_setup["owned"]

    response = _suggest(api_client(owner, organization, COMMIT_MESSAGE), workspace)

    assert response.status_code == 200
    assert response.json() == {"message": "feat: add login"}
    generate.assert_awaited_once_with(
        workspace_id=workspace.id,
        repo_path="/workspace/repo",
        organization_id=organization.id,
        user_id=owner.id,
    )


@pytest.mark.parametrize(
    ("permissions", "missing"),
    [
        ([APIKeyPermission.WORKSPACES_GIT_READ], "harness:run"),
        ([APIKeyPermission.HARNESS_RUN], "git_read"),
    ],
)
def test_commit_message_needs_git_read_and_harness_run(
    api_setup: dict[str, Any], generate, permissions, missing
):
    client = api_client(api_setup["owner"], api_setup["org"], permissions)

    response = _suggest(client, api_setup["owned"])

    assert response.status_code == 403
    assert missing in response.json()["detail"]
    generate.assert_not_awaited()


def test_commit_message_rejects_other_users_and_paths_outside_the_workspace(
    api_setup: dict[str, Any], generate
):
    owner, organization = api_setup["owner"], api_setup["org"]
    workspace = api_setup["owned"]
    as_colleague = api_client(api_setup["stranger"], organization, COMMIT_MESSAGE)
    other_org = create_org()
    outsider = api_client(create_member(other_org, owner), other_org, COMMIT_MESSAGE)

    assert _suggest(as_colleague, workspace).status_code == 404
    assert _suggest(outsider, workspace).status_code == 404
    as_owner = api_client(owner, organization, COMMIT_MESSAGE)
    assert _suggest(as_owner, workspace, "/etc").status_code == 422
    generate.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (ConflictError("Set a small model", code="small_model_missing"), 409, None),
        (NotFoundError("Workspace", "id"), 404, "not_found"),
        (RunnerTimeoutError("working_diff", 75), 504, "runner_timeout"),
        (ValueError("Invalid repository"), 400, "validation_error"),
        (RuntimeError("RPC failed"), 502, "runner_call_failed"),
    ],
)
def test_commit_message_keeps_the_git_error_contract(
    api_setup: dict[str, Any], generate, error, status, code
):
    generate.side_effect = error
    client = api_client(api_setup["owner"], api_setup["org"], COMMIT_MESSAGE)

    response = _suggest(client, api_setup["owned"])

    assert response.status_code == status
    assert response.json() == {
        "detail": str(error),
        "code": code or "small_model_missing",
        "gaps": None,
    }
