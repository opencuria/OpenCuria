"""Working-tree and commit diffs: metadata, bounded patches and failures."""

from __future__ import annotations

import pytest

from src.services.git import patches as git_patches
from src.services.git.patches import parse_diff_z
from src.services.git.protocol import GIT_MAX_DIFF_BYTES, GIT_MAX_DIFF_FILES_WITH_PATCH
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


@pytest.mark.parametrize(
    ("cached", "quote_paths", "include_patch"),
    [
        (False, "true", False),
        (False, "false", True),
        (True, "true", True),
        (True, "false", False),
    ],
)
def test_combined_diff_preserves_paths_and_metadata(
    ws: GitWorkspace, repo: str, cached: bool, quote_paths: str, include_patch: bool
) -> None:
    """Renames, binary/mode changes, deletes and metadata-like paths stay intact."""
    base = ws.root / "repo"
    git(repo, "config", "core.quotepath", quote_paths)
    names = [
        "old name.txt",
        "delete with spaces.txt",
        "mode.py",
        ":100644 100644 x y M",
        "1\t2\tname\nwith newline",
        'quote"\\ä.txt',
    ]
    for name in names:
        (base / name).write_text(f"before {name!r}\n" * 20)
    (base / "binary.bin").write_bytes(bytes(range(256)))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "fixtures")
    (base / names[0]).rename(base / "new\tname\nwith spaces.txt")
    (base / names[1]).unlink()
    (base / names[2]).chmod(0o755)
    for index, name in enumerate(names[3:]):
        (base / name).write_text(f"before {name!r}\n" * 20 + f"after-{index}\n")
    (base / "binary.bin").write_bytes(bytes(range(255, -1, -1)))
    (base / "empty.txt").touch()
    if cached:
        git(repo, "add", "-A")
    args = (["--cached"] if cached else []) + (["--patch"] if include_patch else [])

    rows = parse_diff_z(git(repo, *RAW_DIFF, *args))

    by_path = {row["new_path"]: row for row in rows}
    assert (by_path[names[1]]["status"], by_path[names[1]]["deletions"]) == ("D", 20)
    assert (by_path[names[2]]["additions"], by_path[names[2]]["deletions"]) == (0, 0)
    assert by_path["binary.bin"]["binary"]
    for index, name in enumerate(names[3:]):
        assert by_path[name]["additions"] == 1
        row = by_path[name]
        if include_patch:
            assert "patch" in row
            added = [line for line in row["patch"].splitlines() if line[:6] == "+after"]
            assert added == [f"+after-{index}"]
    if not include_patch:
        assert all("patch" not in row for row in rows)
    if cached:
        renamed = next(row for row in rows if row["status"] == "R")
        assert (renamed["old_path"], renamed["new_path"]) == (
            names[0],
            "new\tname\nwith spaces.txt",
        )
        assert {**by_path["empty.txt"], "patch": None} == {
            **_row("empty.txt", "A"),
            "patch": None,
        }


@pytest.mark.parametrize("copy", [False, True])
def test_combined_diff_renames_and_copies(
    ws: GitWorkspace, repo: str, copy: bool
) -> None:
    old, new = "old short.txt", "new name with many words.txt"
    commit_file(repo, old, "same content\n" * 20, "original")
    (ws.root / "repo" / new).write_text("same content\n" * 20 + "more\n")
    if not copy:
        (ws.root / "repo" / old).unlink()
    git(repo, "add", "-A")

    rows = parse_diff_z(
        git(repo, *RAW_DIFF, "--cached", "--patch", "-C", "--find-copies-harder")
    )

    assert len(rows) == 1
    assert (rows[0]["old_path"], rows[0]["new_path"]) == (old, new)
    assert rows[0]["status"] == ("C" if copy else "R")
    assert (rows[0]["additions"], rows[0]["deletions"]) == (1, 0)
    assert "patch" in rows[0]
    assert "+more" in rows[0]["patch"]


@pytest.mark.parametrize(
    ("tail", "stats"),
    [
        ("bogus\x00", (0, 0)),
        ("x\ty\tbad.txt\x00", (0, 0)),
        ("1\t0\t\x00only-old\x00", (0, 0)),
        ("1\t0\t\x00\x00new.txt\x00", (0, 0)),
        ("1\t1\treal.txt\x00\x00diff --git a/a b c d/e\nold mode 100644\n", (1, 1)),
        (
            (
                '1\t1\treal.txt\x00\x00diff --git "a/broken "b/fixed"\n--- "a/broken\n'
                '+++ "b/fixed"\n@@ -1 +1 @@\n-a\n+b\n'
            ),
            (1, 1),
        ),
        ("", None),
    ],
)
def test_malformed_stats_and_patches_never_invent_files(tail: str, stats) -> None:
    raw = "" if stats is None else ":100644 100644 a b M\x00real.txt\x00"
    rows = parse_diff_z(raw + tail)
    assert rows == ([] if stats is None else [_row("real.txt", "M", *stats)])


def test_patches_respect_per_file_count_and_total_budgets(
    ws: GitWorkspace, repo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(GIT_MAX_DIFF_FILES_WITH_PATCH + 2):
        (ws.root / "repo" / f"file-{index:03}.txt").write_text("new\n")
    (ws.root / "repo" / "000-large.txt").write_text("large\n" * GIT_MAX_DIFF_BYTES)
    git(repo, "add", ".")

    rows = parse_diff_z(git(repo, *RAW_DIFF, "--cached", "--patch"))

    assert "patch" in rows[0]
    assert rows[0]["patch"].endswith("…[truncated]")
    assert len(rows[0]["patch"].encode()) < GIT_MAX_DIFF_BYTES + 32
    assert sum("patch" in row for row in rows) == GIT_MAX_DIFF_FILES_WITH_PATCH
    assert "patch" not in rows[-1]
    assert rows[-1]["additions"] == 1

    git(repo, "reset", "-q")
    for index in range(4):
        (ws.root / "repo" / f"big-{index}.txt").write_text(("x" * 1023 + "\n") * 180)
    git(repo, "add", "big-*.txt")
    monkeypatch.setattr(git_patches, "GIT_MAX_DIFF_TOTAL_BYTES", 400 * 1024)

    rows = parse_diff_z(git(repo, *RAW_DIFF, "--cached", "--patch"))

    assert ["patch" in row for row in rows] == [True, True, False, False]
    assert sum(len(row.get("patch", "")) for row in rows) <= 400 * 1024
    assert all(row["additions"] == 180 for row in rows)
