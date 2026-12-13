"""Git and editor REST inputs: closed shapes, bounds and the contract's operations."""

from __future__ import annotations

from typing import get_args

import pytest
from pydantic import ValidationError

from apps.runners.schemas.git import (
    EDITOR_MAX_BYTES,
    EditorFileWriteIn,
    GitHistoryQuery,
    GitOperation,
    GitOperationIn,
    GitRepoQuery,
)
from common.generated.realtime_runner import GIT_OPERATION_ARGS

REPO = "/workspace/repo"


def test_every_rest_mutation_is_a_contract_operation():
    operations = set(get_args(GitOperation))
    assert operations <= set(GIT_OPERATION_ARGS)
    assert {"commit", "push", "stage_patch", "stash_branch"} <= operations
    assert "repo_snapshot" not in operations  # reads have GET endpoints


def test_repository_paths_are_normalized_and_must_stay_in_the_workspace():
    assert GitRepoQuery(repo_path=f" {REPO} ").repo_path == REPO
    with pytest.raises(ValidationError, match="repo_path"):
        GitRepoQuery(repo_path="/etc")
    with pytest.raises(ValidationError, match="Extra inputs"):
        GitRepoQuery.model_validate({"repo_path": REPO, "env": {}})


def test_history_paging_is_bounded_and_branches_validated():
    query = GitHistoryQuery(repo_path=REPO, branch=" main ")
    assert (query.history_limit, query.history_skip, query.branch) == (50, 0, "main")
    assert GitHistoryQuery(repo_path=REPO, history_limit=500).history_limit == 500
    for fields in ({"history_limit": 0}, {"history_limit": 501}, {"history_skip": -1}):
        with pytest.raises(ValidationError):
            GitHistoryQuery.model_validate({"repo_path": REPO, **fields})
    with pytest.raises(ValidationError, match="branch"):
        GitHistoryQuery(repo_path=REPO, branch="")


def test_operation_arguments_are_checked_and_normalized_like_runner_dispatch():
    created = GitOperationIn(
        operation="create_branch", repo_path=REPO, branch=" feature ", checkout=True
    )
    assert (created.branch, created.checkout) == ("feature", True)
    with pytest.raises(ValidationError, match="message is required"):
        GitOperationIn(operation="commit", repo_path=REPO)
    with pytest.raises(ValidationError, match="Unknown"):
        GitOperationIn(operation="commit", repo_path=REPO, message="x", branch="main")


def test_clients_never_send_identities_environments_or_reads():
    for extra in ({"author_name": "Mallory"}, {"env": {"GIT_DIR": "/x"}}):
        with pytest.raises(ValidationError, match="Extra inputs"):
            GitOperationIn.model_validate(
                {"operation": "commit", "repo_path": REPO, "message": "x", **extra}
            )
    with pytest.raises(ValidationError, match="operation"):
        GitOperationIn.model_validate({"operation": "repo_snapshot", "repo_path": REPO})


def test_editor_saves_fit_the_runner_limit_and_one_socket_frame():
    write = {"path": "/workspace/a", "expected_revision": "abcdef0"}
    assert EditorFileWriteIn(content="a" * EDITOR_MAX_BYTES, **write)
    with pytest.raises(ValidationError, match="exceeds 5 MiB"):
        EditorFileWriteIn(content="é" * (EDITOR_MAX_BYTES // 2 + 1), **write)
    # 2 MiB of control characters: small in UTF-8, six bytes each once escaped.
    with pytest.raises(ValidationError, match="too large to save"):
        EditorFileWriteIn(content="\x01" * (2 * 1024 * 1024 + 1), **write)
    with pytest.raises(ValidationError, match="expected_revision"):
        EditorFileWriteIn(content="", path="/workspace/a", expected_revision="abc")
