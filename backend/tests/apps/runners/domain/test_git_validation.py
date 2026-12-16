"""Git arguments are whitelisted before anything reaches a runner."""

from __future__ import annotations

import pytest

from apps.runners.domain.git_validation import (
    _VALIDATORS,
    GIT_ALLOWED_ARGS,
    SERVER_INJECTED_ARGS,
    validate_git_args,
    validate_repo_path,
)
from apps.runners.schemas.git import GitOperationIn
from common.generated.realtime_runner import GIT_OPERATION_ARGS


def test_operations_and_argument_keys_come_from_the_contract():
    """One map in the realtime contract; clients never send commit identity."""
    assert set(_VALIDATORS) == set(GIT_OPERATION_ARGS) == set(GIT_ALLOWED_ARGS)
    for operation, keys in GIT_OPERATION_ARGS.items():
        assert GIT_ALLOWED_ARGS[operation] == keys - SERVER_INJECTED_ARGS
    assert GIT_OPERATION_ARGS["commit"] == {"message", "author_name", "author_email"}
    assert GIT_ALLOWED_ARGS["commit"] == {"message"}


@pytest.mark.parametrize(
    ("operation", "args"),
    [
        ("rm_rf_everything", {}),
        ("list_repos", {"env": {"GIT_DIR": "/srv/other.git"}}),
        ("repo_snapshot", {"history_limit": 5}),
        ("stage", {"paths": ["a"], "env": {}}),
        ("commit", {"message": "x", "author_name": "Mallory"}),
        ("commit", {"message": "x", "author_email": "m@x.y"}),
        ("commit", {"message": "x", "argv": ["git"]}),
        ("stage", {"paths": ["a"], "hash": "abc123"}),
        ("commit", {"message": "x", "message_b64": "eA=="}),
        ("stage_patch", {"path": "a", "patch": "@@ -1 +1 @@\n-a\n+b\n", "env": {}}),
    ],
)
def test_unknown_operations_and_free_arguments_are_rejected(operation, args):
    """env, author identity, argv and aliases never reach the runner."""
    with pytest.raises(ValueError, match="Unknown"):
        validate_git_args(operation, args)


@pytest.mark.parametrize(
    ("operation", "args", "message"),
    [
        ("stage", {}, "paths is required"),
        ("stage", {"paths": "a.txt"}, "paths is required"),
        ("stage", {"paths": [123]}, "non-empty strings"),
        ("commit", {}, "message is required"),
        ("commit_details", {"commit": "zzz"}, "Invalid commit hash"),
        ("checkout_branch", {"branch": ""}, "branch is required"),
        ("fetch", {"remote": "   "}, "Invalid remote"),
        ("pull", {"branch": "main"}, "remote is required"),
        ("checkout_remote_branch", {"remote_ref": ""}, "remote_ref is required"),
        ("repo_history", {"history_limit": 0}, "history_limit must be"),
        ("repo_history", {"history_limit": 501}, "history_limit must be"),
        ("repo_history", {"history_limit": None}, "history_limit must be"),
        ("repo_history", {"history_skip": -1}, "history_skip must be"),
        ("stash_apply", {"stash": "HEAD"}, "Invalid stash"),
        ("stash_apply", {"stash": "stash@{0}; rm -rf /"}, "Invalid stash"),
        ("stash_pop", {"stash": "stash@{9999999999}"}, "Invalid stash"),
        ("stash_drop", {"stash": "stash@{0} --force"}, "Invalid stash"),
        ("stash_branch", {"stash": "stash@{0}", "branch": ""}, "branch is required"),
        (
            "stage_patch",
            {"path": "../outside", "patch": "@@ -1 +1 @@\n-a\n+b\n"},
            "inside the repository",
        ),
        (
            "stage_patch",
            {"path": "a", "patch": "diff --git a/a b/a\n"},
            "unified diff hunks",
        ),
        (
            "file_content",
            {"path": ".git/config", "revision": "index"},
            "inside the repository",
        ),
        (
            "file_content",
            {"path": "a", "revision": "HEAD:../private"},
            "Invalid file revision",
        ),
        ("file_content", {"path": ""}, "path is required"),
        ("file_content", {"path": "a\x00b"}, "Invalid file path"),
        ("stage", {"paths": ["a"] * 257}, "Too many paths"),
        ("stage", {"paths": ["a" * 257]}, "path too long"),
        ("stage", {"paths": ["a\nb"]}, "Invalid path"),
        ("repo_history", {"history_limit": "many"}, "history_limit must be"),
        ("commit", {"message": "x" * 10001}, "message too long"),
        ("checkout_remote_branch", {"remote_ref": "origin/a\x00b"}, "remote_ref"),
        ("checkout_remote_branch", {"remote_ref": "origin"}, "Invalid remote_ref"),
        (
            "checkout_remote_branch",
            {"remote_ref": "origin/main", "local_name": "   "},
            "Invalid local_name",
        ),
        (
            "merge_into_current",
            {"branch": "main", "message": "m" * 4097},
            "message too long",
        ),
    ],
)
def test_missing_and_malformed_fields_are_rejected(operation, args, message):
    with pytest.raises(ValueError, match=message):
        validate_git_args(operation, args)


@pytest.mark.parametrize(
    ("repo_path", "message"),
    [
        ("", "non-empty string"),
        ("   ", "non-empty string"),
        ("/etc/passwd", "under /workspace"),
        ("/workspace/../etc", "under /workspace"),
        ("/workspace/a\nb", "Invalid repo path"),
        ("/workspace/" + "a" * 512, "too long"),
    ],
)
def test_repo_paths_must_stay_inside_the_workspace(repo_path, message):
    with pytest.raises(ValueError, match=message):
        validate_repo_path(repo_path)


def test_valid_arguments_are_normalized():
    assert validate_repo_path(" /workspace/repo ") == "/workspace/repo"
    assert validate_git_args(
        "create_branch",
        {"branch": " feature ", "start_point": "main", "checkout": False},
    ) == {"branch": "feature", "start_point": "main", "checkout": False}
    assert validate_git_args(
        "repo_history", {"history_limit": 25, "history_skip": 10, "branch": "main"}
    ) == {"history_limit": 25, "history_skip": 10, "branch": "main"}


@pytest.mark.parametrize(
    ("operation", "args", "expected"),
    [
        ("stash_apply", {"stash": " stash@{0} "}, {"stash": "stash@{0}"}),
        (
            "stash_branch",
            {"stash": "stash@{1}", "branch": " topic "},
            {"stash": "stash@{1}", "branch": "topic"},
        ),
        (
            "file_content",
            {"path": "src/a.py", "revision": "head"},
            {"path": "src/a.py", "revision": "head"},
        ),
        (
            "pull",
            {"remote": "origin", "branch": "main"},
            {"remote": "origin", "branch": "main"},
        ),
        ("push", {"set_upstream": 1}, {"set_upstream": True}),
        (
            "rename_branch",
            {"new_branch": " new ", "old_branch": "old"},
            {"new_branch": "new", "old_branch": "old"},
        ),
        ("rename_branch", {"new_branch": "new"}, {"new_branch": "new"}),
        (
            "merge_current_into",
            {"target": "main", "message": "Merge feature"},
            {"target": "main", "message": "Merge feature"},
        ),
        (
            "checkout_remote_branch",
            {"remote_ref": "origin/main", "local_name": " local "},
            {"remote_ref": "origin/main", "local_name": "local"},
        ),
    ],
)
def test_each_operation_keeps_only_its_normalized_arguments(operation, args, expected):
    assert validate_git_args(operation, args) == expected


def test_paths_keep_filename_whitespace_across_validation_layers():
    """A path from Git status addresses that exact file in every operation."""
    path = " leading and trailing "
    validated = GitOperationIn(
        operation="stage", repo_path="/workspace/repo", paths=[path]
    )

    assert validated.paths == [path]
    assert validate_git_args("stage", {"paths": [path]}) == {"paths": [path]}


def test_unstage_requires_head_token_and_validates_rename_source():
    """A stable index alone cannot prove a staged diff's HEAD side is current."""
    payload = {
        "path": "new.txt",
        "old_path": "old.txt",
        "patch": "@@ -1 +1 @@\n-old\n+new\n",
        "expected_index_revision": "a" * 64,
        "expected_worktree_revision": "b" * 64,
        "expected_head_revision": "c" * 64,
    }
    assert validate_git_args("unstage_patch", payload) == payload
    validated = GitOperationIn.model_validate(
        {"operation": "unstage_patch", "repo_path": "/workspace/repo", **payload}
    )
    assert (
        validated.model_dump(exclude={"operation", "repo_path"}, exclude_none=True)
        == payload
    )
    for changes, message in (
        ({"expected_head_revision": None}, "Invalid expected_head_revision"),
        ({"old_path": "../outside"}, "inside the repository"),
        ({"old_path": ".git/config"}, "inside the repository"),
    ):
        with pytest.raises(ValueError, match=message):
            validate_git_args("unstage_patch", {**payload, **changes})
        with pytest.raises(ValueError, match=message):
            GitOperationIn.model_validate(
                {
                    "operation": "unstage_patch",
                    "repo_path": "/workspace/repo",
                    **payload,
                    **changes,
                }
            )
