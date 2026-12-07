"""Diff parsing over real Git output: paths, metadata, renames and budgets."""

from __future__ import annotations

import pytest

from src.services.git import patches as git_patches
from src.services.git.patches import parse_diff_z, split_patch_per_file
from src.services.git.protocol import GIT_MAX_DIFF_BYTES, GIT_MAX_DIFF_FILES_WITH_PATCH
from tests.services.git.conftest import GitWorkspace
from tests.support.git import commit_file, git, make_repo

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


# --- split_patch_per_file over synthetic patches ---------------------------------

MODIFIED = (
    "diff --git a/src/app.py b/src/app.py\n"
    "index 1..2 100644\n"
    "--- a/src/app.py\n"
    "+++ b/src/app.py\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
)


def test_sections_are_keyed_by_their_new_path() -> None:
    deleted = (
        "diff --git a/gone.txt b/gone.txt\n"
        "deleted file mode 100644\n"
        "--- a/gone.txt\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-bye\n"
    )

    files = split_patch_per_file("preamble\n" + MODIFIED + deleted)

    assert files == {"src/app.py": MODIFIED, "gone.txt": deleted}


def test_quoted_and_spaced_paths_resolve_exactly() -> None:
    quoted = (
        'diff --git "a/caf\\303\\251 \\"x\\"\\tz" "b/caf\\303\\251 \\"x\\"\\tz"\n'
        '--- "a/caf\\303\\251 \\"x\\"\\tz"\n'
        '+++ "b/caf\\303\\251 \\"x\\"\\tz"\n'
        "@@ -1 +1 @@\n-a\n+b\n"
    )
    spaced = (
        "diff --git a/my file.txt b/my file.txt\n"
        "--- a/my file.txt\t\n"
        "+++ b/my file.txt\t\n"
        "@@ -1 +1 @@\n-a\n+b\n"
    )

    assert list(split_patch_per_file(quoted + spaced)) == [
        'café "x"\tz',
        "my file.txt",
    ]


def test_renames_and_binary_sections_without_markers() -> None:
    renamed = (
        "diff --git a/old name.txt b/new name.txt\n"
        "similarity index 100%\n"
        "rename from old name.txt\n"
        "rename to new name.txt\n"
    )
    binary = (
        "diff --git a/logo.png b/logo.png\n"
        "index 1..2 100644\n"
        "Binary files a/logo.png and b/logo.png differ\n"
    )
    quoted_binary = (
        'diff --git "a/\\303\\244.bin" "b/\\303\\244.bin"\nBinary files differ\n'
    )
    ambiguous = "diff --git a/x y.bin b/x y.bin\nBinary files differ\n"

    files = split_patch_per_file(renamed + binary + quoted_binary + ambiguous)

    assert list(files) == ["new name.txt", "logo.png", "ä.bin"]


def test_repeated_sections_of_one_path_are_joined() -> None:
    assert split_patch_per_file(MODIFIED + MODIFIED) == {"src/app.py": MODIFIED * 2}
    assert split_patch_per_file("") == {}
    assert split_patch_per_file("no diff header\n") == {}


def test_sections_without_a_real_new_path_are_dropped() -> None:
    both_null = "diff --git a/x b/x\n--- /dev/null\n+++ /dev/null\n@@ -0,0 +0,0 @@\n"
    renamed_away = "diff --git a/x b/x\nrename from x\nrename to /dev/null\n"

    files = split_patch_per_file(both_null + renamed_away + MODIFIED)

    assert files == {"src/app.py": MODIFIED}
