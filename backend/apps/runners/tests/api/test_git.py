"""Git, editor and commit-message REST endpoints: scopes, validation, errors."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.accounts.models import APIKeyPermission
from apps.runners.exceptions import (
    RunnerOfflineError,
    RunnerTimeoutError,
    WorkspaceStateError,
)
from apps.runners.schemas.git import (
    EDITOR_MAX_BYTES,
    EDITOR_MAX_ENCODED_BYTES,
    EditorFileWriteIn,
)
from apps.runners.services.composition import RunnerService
from apps.runners.tests.factories import api_client, create_member, create_org
from common.exceptions import ConflictError, NotFoundError

pytestmark = pytest.mark.django_db
GIT_READ = APIKeyPermission.WORKSPACES_GIT_READ
GIT_WRITE = APIKeyPermission.WORKSPACES_GIT_WRITE
GIT = [GIT_READ, GIT_WRITE]
STAGE = {"operation": "stage", "repo_path": "/workspace/repo", "paths": ["a.txt"]}


@pytest.fixture
def runner_service(monkeypatch):
    """Keep ownership real; replace the runner-facing git and file calls."""
    real = RunnerService(sio_server=None)
    result = {"ok": True, "content": "text", "revision": "a" * 64}
    fake = SimpleNamespace(
        workspace_access=real.workspace_access,
        runner_lifecycle=real.runner_lifecycle,
        git_operations=SimpleNamespace(
            run_git_operation=AsyncMock(return_value=result)
        ),
        file_transfer=SimpleNamespace(
            editor_file_operation=AsyncMock(return_value=result)
        ),
    )
    monkeypatch.setattr("apps.runners.services.composition._root.service", fake)
    return fake


@pytest.fixture
def git(runner_service):
    return runner_service.git_operations.run_git_operation


def _url(workspace, suffix: str) -> str:
    return f"/api/v1/workspaces/{workspace.id}/{suffix}"


def _post(client, url: str, payload: Mapping[str, object]):
    return client.post(url, data=json.dumps(payload), content_type="application/json")


@pytest.mark.parametrize(
    ("path", "query", "operation", "args"),
    [
        ("git/repos/", {}, "list_repos", {}),
        ("git/repo/", {"repo_path": "/workspace/repo"}, "repo_snapshot", {}),
        (
            "git/history/",
            {"repo_path": "/workspace/repo", "history_skip": 10, "branch": "main"},
            "repo_history",
            {"history_limit": 50, "history_skip": 10, "branch": "main"},
        ),
        (
            "git/commits/ABC123/",
            {"repo_path": "/workspace/repo"},
            "commit_details",
            {"commit": "abc123"},
        ),
    ],
)
def test_reads_forward_validated_args_and_return_the_result(
    workspace, owner, organization, git, path, query, operation, args
):
    git.return_value = {"ok": True, "commits": []}

    response = api_client(owner, organization, [GIT_READ]).get(
        _url(workspace, path), query
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "commits": []}
    repo_path = {"repo_path": "/workspace/repo"} if query else {}
    git.assert_awaited_once_with(workspace.id, operation, **repo_path, args=args)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({**STAGE, "message": None}, {"paths": ["a.txt"]}),
        (
            {"operation": "push", "remote": " origin ", "set_upstream": False},
            {"remote": "origin", "set_upstream": False},
        ),
        (
            {
                "operation": "checkout_remote_branch",
                "remote_ref": "origin/feature",
                "local_name": "feature",
            },
            {"remote_ref": "origin/feature", "local_name": "feature"},
        ),
        ({"operation": "commit", "message": "hello"}, {"message": "hello"}),
    ],
)
def test_mutations_forward_normalized_args_with_the_authenticated_user(
    workspace, owner, organization, git, payload, expected
):
    """Null fields are dropped, false flags kept; authors come from the account."""
    response = _post(
        api_client(owner, organization, GIT),
        _url(workspace, "git/operation/"),
        {"repo_path": "/workspace/repo", **payload},
    )

    assert response.status_code == 200
    git.assert_awaited_once_with(
        workspace.id,
        payload["operation"],
        repo_path="/workspace/repo",
        args=expected,
        user=owner,
    )


def test_read_and_write_scopes_are_separate(workspace, owner, organization, git):
    reader = api_client(owner, organization, [GIT_READ])
    writer = api_client(owner, organization, [GIT_WRITE])

    denied = _post(reader, _url(workspace, "git/operation/"), STAGE)
    assert denied.status_code == 403
    assert denied.json()["code"] == "permission_denied"
    git.assert_not_called()
    assert _post(writer, _url(workspace, "git/operation/"), STAGE).status_code == 200
    assert writer.get(_url(workspace, "git/repos/")).status_code == 403


@pytest.mark.parametrize(
    "payload",
    [
        {**STAGE, "operation": "list_repos"},
        {**STAGE, "operation": "working_diff"},
        {**STAGE, "author_name": "Mallory"},
        {**STAGE, "env": {"GIT_DIR": "/srv/other.git"}},
        {**STAGE, "argv": ["git", "status"]},
        {**STAGE, "unknown_field": "x"},
        {"operation": "commit", "repo_path": "/workspace/repo", "hash": "abc123"},
        {**STAGE, "repo_path": "/etc/passwd"},
        {**STAGE, "paths": []},
        {**STAGE, "paths": "a.txt"},
        {"operation": "stage", "paths": ["a.txt"]},
        {
            "operation": "checkout_commit",
            "repo_path": "/workspace/repo",
            "commit": "x!",
        },
        {"operation": "checkout_branch", "repo_path": "/workspace/repo", "branch": ""},
        {"operation": "commit", "repo_path": "/workspace/repo"},
        {"operation": "pull", "repo_path": "/workspace/repo", "branch": "main"},
        {"operation": "rm_rf_everything", "repo_path": "/workspace/repo"},
    ],
)
def test_invalid_mutations_are_rejected_before_dispatch(
    workspace, owner, organization, git, payload
):
    response = _post(
        api_client(owner, organization, GIT), _url(workspace, "git/operation/"), payload
    )

    assert response.status_code == 422
    git.assert_not_called()


@pytest.mark.parametrize(
    ("path", "query"),
    [
        ("git/commits/zzz/", {"repo_path": "/workspace/repo"}),
        ("git/repo/", {"repo_path": "/etc/passwd"}),
        ("git/history/", {"repo_path": "/workspace/repo", "history_limit": 0}),
    ],
)
def test_invalid_reads_are_rejected_before_dispatch(
    workspace, owner, organization, git, path, query
):
    response = api_client(owner, organization, [GIT_READ]).get(
        _url(workspace, path), query
    )

    assert response.status_code == 400
    git.assert_not_called()


def test_other_users_and_unknown_workspaces_are_not_found(
    workspace, owner, colleague, organization, git
):
    as_colleague = api_client(colleague, organization, GIT)

    assert as_colleague.get(_url(workspace, "git/repos/")).status_code == 404
    response = _post(as_colleague, _url(workspace, "git/operation/"), STAGE)
    assert response.status_code == 404
    unknown = api_client(owner, organization, GIT).get(
        f"/api/v1/workspaces/{uuid.uuid4()}/git/repos/"
    )
    assert unknown.status_code == 404
    git.assert_not_called()


@pytest.mark.parametrize(
    ("outcome", "status", "code"),
    [
        ({"ok": False, "code": "conflict", "stderr": "CONFLICT"}, 409, "conflict"),
        ({"ok": False, "code": "timeout"}, 504, "timeout"),
        ({"ok": False, "code": "workspace_unreachable"}, 503, "workspace_unreachable"),
        ({"ok": False, "code": "validation"}, 400, "validation"),
        (RunnerTimeoutError("git:operation", 45), 504, "runner_timeout"),
        (RunnerOfflineError("runner"), 409, "runner_offline"),
        (WorkspaceStateError("workspace is busy"), 409, "workspace_conflict"),
        (ConflictError("conflict"), 409, "conflict"),
    ],
)
def test_runner_results_and_service_errors_map_to_statuses(
    workspace, owner, organization, git, outcome, status, code
):
    if isinstance(outcome, Exception):
        git.side_effect = outcome
    else:
        git.return_value = {**outcome, "message": "failed", "snapshot": {"repos": []}}

    response = _post(
        api_client(owner, organization, GIT), _url(workspace, "git/operation/"), STAGE
    )

    assert response.status_code == status
    assert response.json()["code"] == code
    if isinstance(outcome, dict):
        assert response.json() == {
            **outcome,
            "message": "failed",
            "snapshot": {"repos": []},
        }


def test_programming_errors_fail_the_request_instead_of_relaying_their_text(
    workspace, owner, organization, git
):
    """Only runner call errors become 4xx/5xx answers; a bug is not relayed."""
    git.side_effect = KeyError("internal detail")

    with pytest.raises(KeyError, match="internal detail"):
        _post(
            api_client(owner, organization, GIT),
            _url(workspace, "git/operation/"),
            STAGE,
        )


def test_git_file_content_and_partial_staging_scopes(
    workspace, owner, organization, git
):
    reader = api_client(owner, organization, [GIT_READ])
    writer = api_client(owner, organization, [GIT_WRITE])
    url = _url(workspace, "git/file-content/")
    query = {"repo_path": "/workspace/repo", "path": "a", "revision": "index"}
    patch = {
        "repo_path": "/workspace/repo",
        "operation": "stage_patch",
        "path": "a",
        "patch": "@@ -1 +1 @@\n-old\n+new\n",
        "expected_index_revision": "a" * 64,
        "expected_worktree_revision": "b" * 64,
    }

    assert reader.get(url, query).status_code == 200
    assert git.call_args.args[1] == "file_content"
    assert writer.get(url, query).status_code == 403
    assert _post(reader, _url(workspace, "git/operation/"), patch).status_code == 403
    assert _post(writer, _url(workspace, "git/operation/"), patch).status_code == 200
    assert git.call_args.args[1] == "stage_patch"


def test_editor_reads_and_saves_with_workspace_scopes(
    workspace, owner, organization, runner_service
):
    editor = runner_service.file_transfer.editor_file_operation
    reader = api_client(owner, organization, [APIKeyPermission.WORKSPACES_READ])
    writer = api_client(owner, organization, [APIKeyPermission.WORKSPACES_UPDATE])
    url = _url(workspace, "files/content/")
    payload = {"path": "/workspace/a", "content": "new", "expected_revision": "a" * 64}

    assert reader.get(url, {"path": "/workspace/a"}).status_code == 200
    assert editor.call_args.args[1:] == ("read", {"path": "/workspace/a"})
    assert reader.put(url, json.dumps(payload), "application/json").status_code == 403
    editor.return_value = {"ok": False, "code": "stale_document", "message": "Reload"}
    response = writer.put(url, json.dumps(payload), "application/json")
    assert response.status_code == 409
    assert response.json()["code"] == "stale_document"
    assert editor.call_args.args[1:] == ("write", payload)


@pytest.mark.parametrize(
    "content",
    [
        "\N{GRINNING FACE}" * (EDITOR_MAX_BYTES // 4 + 1),
        # Within 5 MiB of UTF-8, but each character becomes a 6-byte JSON escape.
        "é" * (EDITOR_MAX_ENCODED_BYTES // 6 + 1),
    ],
    ids=["utf8-bytes", "json-escaped"],
)
def test_editor_save_rejects_content_beyond_the_encoded_limits(
    workspace, owner, organization, runner_service, content
):
    writer = api_client(owner, organization, [APIKeyPermission.WORKSPACES_UPDATE])
    # Browsers send non-ASCII text unescaped.
    body = json.dumps(
        {"path": "/workspace/a", "content": content, "expected_revision": "a" * 7},
        ensure_ascii=False,
    )

    response = writer.put(_url(workspace, "files/content/"), body, "application/json")

    assert response.status_code == 422
    runner_service.file_transfer.editor_file_operation.assert_not_called()
    full = "a" * EDITOR_MAX_BYTES
    assert EditorFileWriteIn(path="a", content=full, expected_revision="a" * 7)


def test_editor_hides_workspaces_of_other_organizations(workspace, runner_service):
    other_org = create_org()
    outsider = create_member(other_org)
    client = api_client(outsider, other_org, [APIKeyPermission.WORKSPACES_READ])

    response = client.get(_url(workspace, "files/content/"), {"path": "/workspace/a"})

    assert response.status_code == 404
    runner_service.file_transfer.editor_file_operation.assert_not_called()


COMMIT_MESSAGE = [GIT_READ, APIKeyPermission.HARNESS_RUN]


@pytest.fixture
def generate(monkeypatch) -> AsyncMock:
    """The commit suggestion service behind POST /git/commit-message/."""
    import apps.harness.api.commit_messages as commit_message_api

    generate = AsyncMock(return_value="feat: add login")
    monkeypatch.setattr(
        commit_message_api,
        "CommitMessageService",
        lambda: SimpleNamespace(generate=generate),
    )
    return generate


def _suggest(client, workspace, repo_path: str = "/workspace/repo"):
    return _post(
        client, _url(workspace, "git/commit-message/"), {"repo_path": repo_path}
    )


def test_commit_message_is_generated_for_the_owner(
    workspace, owner, organization, generate
):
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
    [([GIT_READ], "harness:run"), ([APIKeyPermission.HARNESS_RUN], "git_read")],
)
def test_commit_message_needs_git_read_and_harness_run(
    workspace, owner, organization, generate, permissions, missing
):
    response = _suggest(api_client(owner, organization, permissions), workspace)

    assert response.status_code == 403
    assert missing in response.json()["detail"]
    generate.assert_not_awaited()


def test_commit_message_rejects_other_users_and_paths_outside_the_workspace(
    workspace, owner, colleague, organization, generate
):
    as_colleague = api_client(colleague, organization, COMMIT_MESSAGE)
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
    workspace, owner, organization, generate, error, status, code
):
    generate.side_effect = error

    response = _suggest(api_client(owner, organization, COMMIT_MESSAGE), workspace)

    assert response.status_code == status
    assert response.json() == {
        "detail": str(error),
        "code": code or "small_model_missing",
        "gaps": None,
    }
