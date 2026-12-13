"""Working-tree and commit diffs: metadata, bounded patches and failures."""

from __future__ import annotations

import pytest

from src.services.git.protocol import GIT_MAX_DIFF_FILES_WITH_PATCH
from tests.services.git.conftest import GitWorkspace
from tests.support.git import commit_file, git, make_repo, run_git

RAW_DIFF = ["diff", "--raw", "--numstat", "-z"]


def _row(
    path: str, status: str = "M", additions: int = 0, deletions: int = 0
) -> dict[str, object]:
    return {
        "old_path": path,
        "new_path": path,
        "status": status,
        "additions": additions,
        "deletions": deletions,
        "binary": False,
    }


@pytest.fixture
def repo(ws: GitWorkspace):
    return make_repo(ws.root / "repo")


async def test_working_diff_splits_staged_unstaged_untracked_and_binary(
    ws: GitWorkspace, repo: str
) -> None:
    (ws.root / "repo" / "staged.txt").write_text("one\n")
    (ws.root / "repo" / "blob.bin").write_bytes(bytes(range(256)) * 64)
    git(repo, "add", "staged.txt", "blob.bin")
    (ws.root / "repo" / "README.md").write_text("# changed\n")
    (ws.root / "repo" / "notes.txt").write_text("hello\nworld\n")

    diff = (await ws.op("working_diff"))["diff"]

    staged = {row["new_path"]: row for row in diff["staged"]}
    unstaged = {row["new_path"]: row for row in diff["unstaged"]}
    assert set(staged) == {"staged.txt", "blob.bin"}
    assert set(unstaged) == {"README.md", "notes.txt"}
    assert "+one" in staged["staged.txt"]["patch"]
    assert staged["blob.bin"]["binary"]
    assert "+# changed" in unstaged["README.md"]["patch"]
    assert unstaged["notes.txt"]["status"] == "A"
    assert "+hello\n+world" in unstaged["notes.txt"]["patch"]
    for argv, _, _ in ws.runtime.calls:
        assert isinstance(argv, list)


@pytest.mark.parametrize("files", [1, GIT_MAX_DIFF_FILES_WITH_PATCH + 1])
async def test_working_diff_exec_budget(
    ws: GitWorkspace, repo: str, files: int
) -> None:
    """One diff traversal per side, independent of the number of files."""
    for index in range(files):
        (ws.root / "repo" / f"file-{index}.txt").write_text("staged\n")
    git(repo, "add", ".")
    for index in range(files):
        (ws.root / "repo" / f"file-{index}.txt").write_text("unstaged\n")

    diff = (await ws.op("working_diff"))["diff"]

    for side in ("staged", "unstaged"):
        rows = diff[side]
        assert len(rows) == files
        assert sum("patch" in row for row in rows) == min(
            files, GIT_MAX_DIFF_FILES_WITH_PATCH
        )
    assert sum(argv[:2] == ["git", "diff"] for argv in ws.argv_since(0)) == 2
    assert len(ws.runtime.calls) == 7


async def test_working_diff_keeps_conflicts_next_to_patches(
    ws: GitWorkspace, repo: str
) -> None:
    commit_file(repo, "regular.txt", "before\n", "regular file")
    git(repo, "checkout", "-q", "-b", "feature")
    commit_file(repo, "README.md", "feature\n", "feature")
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "README.md", "main\n", "main")
    assert (await run_git(["git", "merge", "feature"], repo))[0] == 1
    (ws.root / "repo" / "regular.txt").write_text("staged\n")
    git(repo, "add", "regular.txt")
    (ws.root / "repo" / "regular.txt").write_text("unstaged\n")

    diff = (await ws.op("working_diff"))["diff"]

    assert [
        (r["new_path"], r["additions"], r["deletions"]) for r in diff["staged"]
    ] == [
        ("README.md", 0, 0),
        ("regular.txt", 1, 1),
    ]
    unstaged = {row["new_path"]: row for row in diff["unstaged"]}
    assert unstaged["README.md"]["status"] == "M"
    assert "+unstaged" in unstaged["regular.txt"]["patch"]


@pytest.mark.parametrize("kind", ["root", "regular", "merge"])
async def test_commit_details_use_one_first_parent_diff(
    ws: GitWorkspace, repo: str, kind: str
) -> None:
    root = git(repo, "rev-parse", "HEAD").strip()
    if kind != "root":
        git(repo, "commit", "-q", "--allow-empty", "-m", "subject", "-m", "body line")
        commit_file(repo, "second.txt", "second\n", "second")
    if kind == "merge":
        git(repo, "checkout", "-q", "-b", "feature", root)
        commit_file(repo, "feature.txt", "feature\n", "feature")
        git(repo, "checkout", "-q", "main")
        git(repo, "merge", "-q", "--no-ff", "feature", "-m", "merge")
    head = git(repo, "rev-parse", "HEAD").strip()

    details = (await ws.op("commit_details", commit=head))["details"]

    path = {"root": "README.md", "regular": "second.txt", "merge": "feature.txt"}[kind]
    assert details["hash"] == head
    assert details["file_changes"] == [_row(path, "A", 1)]
    assert (details["parents"] == []) is (kind == "root")
    assert sum("--raw" in argv for argv in ws.argv_since(0)) == 1
    assert all("--patch" not in argv for argv in ws.argv_since(0))
    if kind == "regular":
        body = await ws.op(
            "commit_details", commit=git(repo, "rev-parse", "HEAD~1").strip()
        )
        assert body["details"]["message"] == "subject"
        assert "body line" in body["details"]["body"]


async def test_diff_failures_are_redacted_and_commit_details_best_effort(
    ws: GitWorkspace, repo: str
) -> None:
    (ws.root / "repo" / "README.md").write_text("changed\n")
    original = ws.runtime.exec_command_wait

    async def fail_diff(instance_id, command, *args, **kwargs):
        if "--raw" in command:
            return 128, "failed https://user:secret@example.test/repo"
        return await original(instance_id, command, *args, **kwargs)

    ws.runtime.exec_command_wait = fail_diff
    failed = await ws.op("working_diff")
    assert (failed["ok"], failed["code"], failed["exit_code"]) == (
        False,
        "git_failed",
        128,
    )
    assert "secret" not in failed["stderr"]
    head = git(repo, "rev-parse", "HEAD").strip()
    assert (await ws.op("commit_details", commit=head))["details"]["file_changes"] == []


# --- parse_diff_z over real git output -----------------------------------------------
