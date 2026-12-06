"""Pure Git RPC rules: validation, allow-list, guest scripts and redaction."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from src.generated.realtime_runner import GIT_OPERATION_ARGS
from src.runtime.guest_paths import guest_temp_path
from src.services.git.commands import (
    GIT_ASKPASS_SCRIPT_BODY,
    build_git_env,
    discovery_find_args,
    git_exec_wrapper_argv,
)
from src.services.git.parsing import changes_from_status_v2, discovery_repo_roots
from src.services.git.protocol import (
    GIT_OPERATIONS,
    GitError,
    check_git_args_allowed,
    git_error_payload,
    git_timeout_for,
)
from src.services.git.validation import (
    is_workspace_path,
    normalize_relative_path,
    normalize_repo_arg,
    parse_single_path_output,
    validate_author_email,
    validate_author_name,
    validate_branch_name,
    validate_commit_hash,
    validate_optional_branch,
    validate_remote_ref,
)
from tests.support.git import git, make_repo, unwrap_git_exec_argv
from tests.support.local_runtime import run_guest_command_sync


@pytest.fixture(autouse=True)
def _isolated_git(git_env: None) -> None:
    """Scratch repositories never read the host's Git configuration."""


def test_repo_and_relative_paths_stay_inside_workspace() -> None:
    assert normalize_repo_arg(None) == "/workspace"
    assert normalize_repo_arg("/workspace/a") == "/workspace/a"
    for bad in ("/etc/passwd", "/workspace/../etc", "/workspace\x00evil"):
        with pytest.raises(
            ValueError, match=r"Invalid repo path|Repo path must be under /workspace"
        ):
            normalize_repo_arg(bad)
    assert normalize_relative_path("a/b.txt") == "a/b.txt"
    for bad in ("/abs/path", "../escape", ""):
        with pytest.raises(
            ValueError,
            match=r"path (escapes repository|must be a non-empty string|must be repo-relative)",
        ):
            normalize_relative_path(bad)


@pytest.mark.parametrize(
    ("path", "inside"),
    [
        ("/workspace", True),
        ("/workspace/a", True),
        ("/workspace/a/../b", True),
        ("/workspace/../etc", False),
        ("/workspace/..", False),
        ("/etc/passwd", False),
        ("/workspace\x00evil", False),
        ("/workspace/a\nb", False),
        ("/workspace/a\rb", False),
        ("", False),
        ("/workspacespoof", False),
        ("/workspace-link", False),
    ],
)
def test_is_workspace_path(path: str, inside: bool) -> None:
    assert is_workspace_path(path) is inside


def test_parse_single_path_output_rejects_ambiguous_output() -> None:
    assert parse_single_path_output("  /workspace/a/.git \n") == "/workspace/a/.git"
    for bad in ("", "   \n", "/a\n/b\n", "/workspace/a\x00", "l1\r\nl2"):
        assert parse_single_path_output(bad) is None


def test_ref_validators() -> None:
    assert validate_branch_name("feature/x") == "feature/x"
    for bad in ["-foo", "..", "a..b", "a b", "a~b", "a:b", "@{1}", "", "a//b"]:
        with pytest.raises(ValueError, match="Invalid branch"):
            validate_branch_name(bad)
    assert validate_commit_hash("AbC123") == "abc123"
    for bad in ("xyz", ""):
        with pytest.raises(ValueError, match="Invalid commit"):
            validate_commit_hash(bad)
    assert validate_remote_ref("  origin/feat/nested  ") == "origin/feat/nested"
    for bad in ("noslash", "-origin/x", "", "origin/", "/x", "x" * 256):
        with pytest.raises(ValueError, match="Invalid remote_ref"):
            validate_remote_ref(bad)
    assert validate_optional_branch(None) is None
    with pytest.raises(ValueError, match="Invalid branch"):
        validate_optional_branch("-bad")


def test_author_identity_validation() -> None:
    assert validate_author_name(" T ") == "T"
    assert validate_author_email(" t@example.com ") == "t@example.com"
    for bad in ("", "a\nb", "T\x00x", "x" * 256):
        with pytest.raises(
            ValueError,
            match=r"Invalid author identity|author_name (must be non-empty|too long)",
        ):
            validate_author_name(bad)
    for bad in ("", "a\rb@c", "x" * 321 + "@e.c", "no-at-sign"):
        with pytest.raises(
            ValueError,
            match=r"Invalid author(_email| identity)|author_email (must be non-empty|too long)",
        ):
            validate_author_email(bad)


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


def test_git_env_is_non_interactive_and_never_offers_the_token_to_ssh() -> None:
    env = build_git_env(askpass_script=guest_temp_path("x.sh"))
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_PAGER"] == "cat"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]
    assert env["GIT_ASKPASS"] == guest_temp_path("x.sh")
    assert "SSH_ASKPASS" not in env
    assert "SSH_ASKPASS_REQUIRE" not in env
    # Keyword-only: a positional token mapping cannot be passed by mistake.
    parameters = inspect.signature(build_git_env).parameters.values()
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in parameters)


def test_exec_wrapper_keeps_argv_literal_and_tolerates_missing_credentials(
    tmp_path: Path,
) -> None:
    argv = git_exec_wrapper_argv(["git", "status"])
    assert argv[3:] == ["opencuria-git-exec", "git", "status"]
    assert unwrap_git_exec_argv(argv) == ["git", "status"]
    assert unwrap_git_exec_argv(["git", "status"]) is None
    # dash aborts an unguarded ``. <missing>``; the guard must keep git running.
    script = argv[2].replace("/root/.opencuria-env.sh", str(tmp_path / "missing.sh"))
    probe = run_guest_command_sync(
        ["sh", "-c", script, argv[3], "printf", "ok:%s", "yes"]
    )
    assert (probe.returncode, probe.stdout) == (0, "ok:yes")
    evil = git_exec_wrapper_argv(["git", "commit", "-m", "x'; rm -rf /; echo '"])
    assert evil[-1] == "x'; rm -rf /; echo '"
    assert "rm -rf" not in evil[2]


@pytest.mark.parametrize(
    ("prompt", "code", "output"),
    [
        ("Username for 'https://github.com':", 0, "x-access-token\n"),
        ("Password for 'https://x-access-token@github.com':", 0, "SECRET-123"),
        ("Enter passphrase for key '/root/.ssh/id_ed25519':", 1, ""),
        ("Are you sure you want to continue connecting (yes/no)?", 1, ""),
    ],
)
def test_askpass_answers_only_github_prompts(
    tmp_path: Path, prompt: str, code: int, output: str
) -> None:
    script = tmp_path / "askpass.sh"
    script.write_text("#!/bin/sh\n" + GIT_ASKPASS_SCRIPT_BODY + "\n")
    script.chmod(0o700)
    result = run_guest_command_sync(
        [str(script), prompt],
        env={"GITHUB_TOKEN": "SECRET-123", "PATH": "/usr/bin:/bin"},
    )
    assert (result.returncode, result.stdout) == (code, output)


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


def test_discovery_parsing_drops_paths_outside_workspace() -> None:
    assert discovery_find_args()[:2] == ["find", "/workspace"]
    assert discovery_repo_roots("/workspace/a/.git\x00/etc/x/.git\x00") == [
        "/workspace/a"
    ]


def test_status_v2_parsing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "r")
    status = ["status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z"]
    (tmp_path / "r" / "old.txt").write_text("same\n")
    git(repo, "add", "old.txt")
    git(repo, "commit", "-m", "old")
    git(repo, "mv", "old.txt", "new.txt")
    (tmp_path / "r" / "staged.txt").write_text("s\n")
    git(repo, "add", "staged.txt")
    (tmp_path / "r" / "README.md").write_text("# modified\n")
    (tmp_path / "r" / "untracked.txt").write_text("u\n")

    changes, branch = changes_from_status_v2(git(repo, *status))

    by_path = {change["path"]: change for change in changes}
    assert branch["head"] == "main"
    assert (by_path["staged.txt"]["staged"], by_path["staged.txt"]["unstaged"]) == (
        "A",
        None,
    )
    assert (by_path["README.md"]["staged"], by_path["README.md"]["unstaged"]) == (
        None,
        "M",
    )
    assert by_path["untracked.txt"]["unstaged"] == "untracked"
    assert (by_path["new.txt"]["staged"], by_path["new.txt"]["old_path"]) == (
        "R",
        "old.txt",
    )

    git(repo, "checkout", "-q", "--", "README.md")
    git(repo, "commit", "-m", "rename")
    git(repo, "checkout", "-b", "side")
    (tmp_path / "r" / "README.md").write_text("# side\n")
    git(repo, "commit", "-am", "side")
    git(repo, "checkout", "main")
    (tmp_path / "r" / "README.md").write_text("# main\n")
    git(repo, "commit", "-am", "main")
    merge = run_guest_command_sync(["git", "-C", repo, "merge", "side"])
    assert merge.returncode == 1, merge.stdout
    changes, _ = changes_from_status_v2(git(repo, *status))
    assert next(c for c in changes if c["path"] == "README.md")["conflict"] == "UU"
