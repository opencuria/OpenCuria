"""Pure Git RPC rules: validation, allow-list, guest scripts and redaction."""

from __future__ import annotations

import pytest

from src.generated.realtime_runner import GIT_OPERATION_ARGS
from src.services.git.protocol import (
    GIT_OPERATIONS,
    GitError,
    check_git_args_allowed,
    git_error_payload,
    git_timeout_for,
)


@pytest.fixture(autouse=True)
def _isolated_git(git_env: None) -> None:
    """Scratch repositories never read the host's Git configuration."""


def test_allow_list_is_the_contract_argument_map() -> None:
    """The runner checks the contract's per-operation argument map."""
    assert "exec" not in GIT_OPERATIONS
    assert tuple(GIT_OPERATION_ARGS) == GIT_OPERATIONS
    assert GIT_OPERATION_ARGS["list_repos"] == frozenset()
    assert GIT_OPERATION_ARGS["repo_history"] == {
        "history_limit",
        "history_skip",
        "branch",
    }
    assert GIT_OPERATION_ARGS["commit"] == {"message", "author_name", "author_email"}
    assert GIT_OPERATION_ARGS["checkout_remote_branch"] == {"remote_ref", "local_name"}
    for operation, args in [
        ("commit", {"message_b64": "eA=="}),
        ("repo_snapshot", {"env": {}}),
        ("working_diff", {"paths": ["a"]}),
    ]:
        with pytest.raises(ValueError, match="Unknown argument"):
            check_git_args_allowed(operation, args)
    check_git_args_allowed("commit", {"message": "m", "author_name": "T"})
    assert git_timeout_for("fetch") >= 60.0 >= git_timeout_for("repo_snapshot")


@pytest.mark.parametrize(
    ("stderr", "secret", "expected"),
    [
        ("https://x-access-token:ghp_abc123@github.com/o/r.git", "ghp_abc123", "***"),
        (
            "https://deploy:s3cr3t-p@ssw0rd@git.example.com/o/r.git",
            "s3cr3t-p@ssw0rd",
            "https://***@git.example.com/o/r.git",
        ),
    ],
)
def test_error_payload_redacts_credentials(
    stderr: str, secret: str, expected: str
) -> None:
    payload = git_error_payload(
        GitError("network_failed", "fetch failed", exit_code=1, stderr=stderr)
    )
    assert secret not in str(payload)
    assert expected in payload["stderr"]
