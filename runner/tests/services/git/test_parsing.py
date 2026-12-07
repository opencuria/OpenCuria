"""Parsing of Git porcelain output: status, history, stashes, refs and discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.services.git.commands import (
    discovery_find_args,
)
from src.services.git.parsing import (
    changes_from_status_v2,
    discovery_repo_roots,
    parse_ahead_behind,
    parse_for_each_ref,
    parse_log_us_rs,
    parse_stash_list,
    split_nul_fields,
)
from src.services.git.protocol import FIELD_SEP, RECORD_SEP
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


def _records(*rows: list[str]) -> str:
    return "".join(FIELD_SEP.join(row) + RECORD_SEP + "\n" for row in rows)


COMMIT = [
    " " + "a" * 40 + " ",
    "",
    "b" * 40 + " " + "c" * 40,
    " Ada ",
    "ada@example.com",
    "2026-01-01T00:00:00+00:00",
    "Bob",
    "bob@example.com",
    "2026-01-02T00:00:00+00:00",
    " Subject ",
    "\nBody line\n\n",
]


def test_log_records_become_commits_with_parents_and_trimmed_fields() -> None:
    (commit,) = parse_log_us_rs(_records(COMMIT))

    assert commit == {
        "hash": "a" * 40,
        "short_hash": "aaaaaaa",
        "message": "Subject",
        "body": "Body line",
        "author": "Ada",
        "author_email": "ada@example.com",
        "author_date": "2026-01-01T00:00:00+00:00",
        "committer": "Bob",
        "committer_email": "bob@example.com",
        "committer_date": "2026-01-02T00:00:00+00:00",
        "parents": ["b" * 40, "c" * 40],
    }


def test_short_blank_or_hashless_log_records_are_skipped() -> None:
    root = [*COMMIT[:1], "abc1234", "", *COMMIT[3:]]

    commits = parse_log_us_rs(
        _records(COMMIT[:10], ["  ", *COMMIT[1:]], root) + "\n\n" + RECORD_SEP
    )

    assert [(c["short_hash"], c["parents"]) for c in commits] == [("abc1234", [])]


STASH = [
    "stash@{1}",
    "d" * 40,
    "e" * 40 + " " + "f" * 40,
    "Ada",
    "ada@example.com",
    "2026-01-03T00:00:00+00:00",
    "Bob",
    "bob@example.com",
    "2026-01-04T00:00:00+00:00",
    " WIP on main: work ",
]


def test_stash_records_keep_their_selector_and_first_parent_as_base() -> None:
    (stash,) = parse_stash_list(_records(STASH))

    assert stash == {
        "selector": "stash@{1}",
        "hash": "d" * 40,
        "base_hash": "e" * 40,
        "message": "WIP on main: work",
        "author": "Ada",
        "author_email": "ada@example.com",
        "timestamp": "2026-01-03T00:00:00+00:00",
        "author_date": "2026-01-03T00:00:00+00:00",
        "committer": "Bob",
        "committer_email": "bob@example.com",
        "committer_date": "2026-01-04T00:00:00+00:00",
    }


def test_stash_records_with_bad_selectors_or_hashes_are_dropped() -> None:
    rows = [
        ["stash@{0}..stash@{1}", *STASH[1:]],
        [STASH[0], " ", *STASH[2:]],
        [STASH[0], STASH[1], "", *STASH[3:]],
        STASH[:9],
    ]

    stashes = parse_stash_list(_records(*rows))

    assert [(s["selector"], s["base_hash"]) for s in stashes] == [("stash@{1}", None)]


def test_refs_split_into_local_branches_and_remote_tracking_refs() -> None:
    output = _records(
        [
            "refs/heads/main",
            "main",
            "1" * 40,
            "commit",
            "origin/main",
            "[ahead 2]",
            "*",
        ],
        ["refs/heads/topic", "topic", "2" * 40, "commit", "", "", " "],
        ["refs/remotes/origin/main", "origin/main", "3" * 40, "commit", "", "", ""],
        ["refs/tags/v1", "v1", "4" * 40, "tag", "", "", ""],
        ["refs/heads/broken", "broken", "", "commit", "", "", ""],
        ["refs/heads/short", "short", "5" * 40],
    )

    branches, remotes = parse_for_each_ref(output)

    assert branches == [
        {
            "name": "main",
            "tip_hash": "1" * 40,
            "upstream": "origin/main",
            "track": "[ahead 2]",
            "current": True,
        },
        {
            "name": "topic",
            "tip_hash": "2" * 40,
            "upstream": None,
            "track": "",
            "current": False,
        },
    ]
    assert remotes == [{"name": "origin/main", "tip_hash": "3" * 40}]


@pytest.mark.parametrize(
    ("track", "expected"),
    [
        ("", (0, 0)),
        ("[ahead 3]", (3, 0)),
        ("[behind 12]", (0, 12)),
        ("[ahead 1, behind 2]", (1, 2)),
        ("[gone]", (0, 0)),
    ],
)
def test_ahead_behind_counts_come_from_the_track_string(track, expected) -> None:
    assert parse_ahead_behind(track) == expected


@pytest.mark.parametrize(
    ("output", "fields"),
    [
        ("", []),
        ("a\0b\0", ["a", "b"]),
        ("a\0\0b\0", ["a", "", "b"]),
        ("a\0b", ["a", "b"]),
        ("\0", [""]),
    ],
)
def test_nul_output_keeps_empty_fields_but_not_the_trailing_one(output, fields) -> None:
    assert split_nul_fields(output) == fields


def test_discovery_keeps_unique_sorted_roots_up_to_the_limit() -> None:
    found = "\0".join(
        [
            "/workspace/b/.git",
            "/workspace/a/.git",
            "/workspace/a/.git",
            "/workspace/a/.git/modules/x/.git",
            "/workspace/c/.git",
            "/workspace/notgit",
            "",
        ]
    )

    assert discovery_repo_roots(found, limit=2) == ["/workspace/a", "/workspace/b"]
    assert discovery_repo_roots("/workspace/.git\0") == ["/workspace"]
