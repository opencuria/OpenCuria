"""Parsing of Git porcelain output: status, history, stashes, refs and discovery."""

from __future__ import annotations

from pathlib import Path

from src.services.git.commands import (
    discovery_find_args,
)
from src.services.git.parsing import changes_from_status_v2, discovery_repo_roots
from tests.support.git import git, make_repo
from tests.support.local_runtime import run_guest_command_sync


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
