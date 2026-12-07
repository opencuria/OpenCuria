"""Git argument validation: workspace paths, refs, stash selectors and identities."""

from __future__ import annotations

import pytest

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
