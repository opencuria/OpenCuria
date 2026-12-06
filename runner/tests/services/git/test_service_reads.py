"""Read operations: repo list, snapshot, history, stashes and batched reads."""

from __future__ import annotations

import asyncio
import itertools
import os
import shlex
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.services.git import commands as git_commands
from src.services.git.commands import (
    GIT_SOURCE_ENV_SCRIPT,
    head_read_argv,
    parse_git_reads,
    snapshot_read_argv,
)
from src.services.git.protocol import FIELD_SEP, RECORD_SEP, GitError
from tests.services.git.conftest import GitWorkspace
from tests.support.git import commit_file, git, git_service, guest_repo, make_repo
from tests.support.local_runtime import run_guest_command_sync

MARKER = "a" * 32
STATUS = "# branch.oid " + "b" * 40 + "\0# branch.head main\0"
NEUTRAL = {"merging": False, "rebasing": False, "cherry_picking": False}


def _snapshot_commands(ref_format: str) -> list[list[str]]:
    """Return the separate commands of the snapshot batch (its ref format)."""
    return [
        ["git", "status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z"],
        [
            "git",
            "for-each-ref",
            f"--format={ref_format}",
            "refs/heads",
            "refs/remotes",
            "refs/tags",
        ],
        ["git", "remote"],
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
    ]


def _frame(reads: list[tuple[int, str]]) -> str:
    return "".join(f"{output}\0{MARKER}:{code}\0" for code, output in reads)


def _run(
    argv: list[str], cwd: Path, env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Run *argv* with stderr merged into stdout, as the batches do (``2>&1``)."""
    merged = ["sh", "-c", 'exec "$@" 2>&1', "sh", *argv]
    done = run_guest_command_sync(merged, cwd=cwd, env=env, timeout=10)
    return done.returncode, done.stdout


def _local(argv: list[str]) -> list[str]:
    """Drop credential sourcing so the fixed batch runs against the host."""
    argv[2] = argv[2].removeprefix(GIT_SOURCE_ENV_SCRIPT)
    return argv


def _fixed_marker():
    return patch(
        "src.services.git.snapshots.uuid.uuid4",
        return_value=SimpleNamespace(hex=MARKER),
    )


# --- list_repos --------------------------------------------------------------


async def test_list_repos_returns_light_entries(ws: GitWorkspace) -> None:
    repo = make_repo(ws.root / "repo")
    git(repo, "checkout", "-q", "-b", "feature")
    make_repo(ws.root / "other")

    result = await ws.op("list_repos", None)

    assert [entry["path"] for entry in result["repos"]] == [
        "/workspace/other",
        "/workspace/repo",
    ]
    entry = result["repos"][1]
    assert entry == {
        "id": "/workspace/repo",
        "name": "repo",
        "path": "/workspace/repo",
        "current_branch": "feature",
        "head_hash": git(repo, "rev-parse", "HEAD").strip(),
    }
    # No status, log or ref enumeration for the list path.
    assert all(
        argv[1] == "rev-parse" for argv in ws.argv_since(0) if argv[:1] == ["git"]
    )


@pytest.mark.parametrize("repo_count", [1, 5])
async def test_list_repos_exec_budget(ws: GitWorkspace, repo_count: int) -> None:
    """Guest execs grow by four per repository, including the HEAD batch."""
    for index in range(repo_count):
        make_repo(ws.root / f"repo-{index:02d}")
    assert (await ws.op("list_repos", None))["ok"]
    assert len(ws.runtime.calls) == 4 * repo_count + 3


@pytest.mark.parametrize("state", ["detached", "unborn", "root"])
async def test_list_and_snapshot_head_states(ws: GitWorkspace, state: str) -> None:
    repo = ws.root if state == "root" else ws.root / "repo"
    if state == "unborn":
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
    else:
        make_repo(repo)
    if state == "detached":
        git(repo, "checkout", "-q", "--detach")
    head = None if state == "unborn" else git(repo, "rev-parse", "HEAD").strip()
    path = "" if state == "root" else "repo"

    listed = (await ws.op("list_repos", None))["repos"]
    snapshot = (await ws.op("repo_snapshot", path))["snapshot"]

    assert [entry["path"] for entry in listed] == [f"/workspace/{path}".rstrip("/")]
    branch = "main" if state == "root" else None
    assert (listed[0]["current_branch"], listed[0]["head_hash"]) == (branch, head)
    expected_branch = None if state == "detached" else "main"
    assert (snapshot["current_branch"], snapshot["head_hash"]) == (
        expected_branch,
        head,
    )
    if state == "unborn":
        assert snapshot["commits"] == []


async def test_list_rechecks_head_after_checkout(ws: GitWorkspace) -> None:
    repo = make_repo(ws.root / "repo")
    first = (await ws.op("list_repos", None))["repos"][0]
    git(repo, "checkout", "-q", "-b", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", "New HEAD")
    second = (await ws.op("list_repos", None))["repos"][0]
    assert (first["current_branch"], second["current_branch"]) == ("main", "feature")
    assert first["head_hash"] != second["head_hash"]


# --- repo_snapshot / repo_history ---------------------------------------------


async def test_repo_snapshot_carries_status_refs_and_first_history_page(
    ws: GitWorkspace,
) -> None:
    repo = make_repo(ws.root / "repo")
    commit_file(repo, "feature.txt", "f\n", "second")
    (ws.root / "repo" / "README.md").write_text("# changed\n")
    (ws.root / "repo" / "new-staged.txt").write_text("s\n")
    git(repo, "add", "new-staged.txt")
    (ws.root / "repo" / "untracked.txt").write_text("u\n")

    result = await ws.op("repo_snapshot")

    snapshot = result["snapshot"]
    assert snapshot["path"] == "/workspace/repo"
    assert snapshot["current_branch"] == "main"
    assert [branch["name"] for branch in snapshot["branches"]] == ["main"]
    assert [commit["message"] for commit in snapshot["commits"]] == [
        "second",
        "initial",
    ]
    assert (snapshot["history_limit"], snapshot["history_skip"]) == (50, 0)
    assert snapshot["merge_state"] == NEUTRAL
    changes = {change["path"]: change for change in snapshot["changes"]}
    assert changes["new-staged.txt"]["staged"]
    assert not changes["untracked.txt"]["staged"]
    assert not (await ws.op("repo_snapshot", None))["ok"]


@pytest.mark.parametrize("untracked", [0, 200])
async def test_repo_snapshot_exec_budget(ws: GitWorkspace, untracked: int) -> None:
    """Validation, refs, history and stashes take ten execs at any tree size."""
    make_repo(ws.root / "repo")
    for index in range(untracked):
        (ws.root / "repo" / f"untracked-{index:04}.txt").touch()
    result = await ws.op("repo_snapshot")
    assert len(result["snapshot"]["changes"]) == untracked
    assert len(ws.runtime.calls) == 10


async def test_repo_history_pages_filters_and_clamps(ws: GitWorkspace) -> None:
    repo = make_repo(ws.root / "repo")
    git(repo, "checkout", "-q", "-b", "feature")
    feature_tip = commit_file(repo, "feature.txt", "f\n", "feature tip")
    git(repo, "checkout", "-q", "main")
    for index in range(4):
        commit_file(repo, f"f{index}.txt", "x\n", f"c{index}")

    page = await ws.op("repo_history", history_limit=2, history_skip=1)
    assert len(page["commits"]) == 2
    assert page["has_more"]
    assert (page["history_limit"], page["history_skip"], page["repo_path"]) == (
        2,
        1,
        "/workspace/repo",
    )
    feature = await ws.op("repo_history", branch="feature")
    main = await ws.op("repo_history", branch="main")
    assert feature_tip in {commit["hash"] for commit in feature["commits"]}
    assert feature_tip not in {commit["hash"] for commit in main["commits"]}
    assert (await ws.op("repo_history", branch="missing"))["code"] == "unknown_branch"
    assert (await ws.op("repo_history", history_limit=9999))["history_limit"] == 500
    assert (await ws.op("repo_history", history_limit=0))["history_limit"] == 1
    assert (await ws.op("repo_history", history_skip=-5))["history_skip"] == 0
    bad = await ws.op("repo_history", history_limit="many")
    assert bad["code"] == "invalid_argument"

    (ws.root / "fresh").mkdir()
    git(ws.root / "fresh", "init", "-q", "-b", "main")
    empty = await ws.op("repo_history", "fresh")
    assert (empty["commits"], empty["has_more"]) == ([], False)


async def test_history_spans_all_branches_and_lists_stashes_separately(
    ws: GitWorkspace,
) -> None:
    """Stash internals and notes never become history rows."""
    repo = make_repo(ws.root / "repo")
    git(repo, "checkout", "-q", "-b", "feature")
    feature_tip = commit_file(repo, "feature.txt", "f\n", "feature tip")
    git(repo, "checkout", "-q", "main")
    git(repo, "update-ref", "refs/remotes/origin/feature", feature_tip)
    git(repo, "notes", "add", "-m", "hidden note", "HEAD")
    notes_tip = git(repo, "rev-parse", "refs/notes/commits").strip()
    (ws.root / "repo" / "README.md").write_text("# stashed\n")
    (ws.root / "repo" / "new.txt").write_text("untracked\n")
    git(repo, "stash", "push", "-q", "-u", "-m", "stash entry")
    stash_tip = git(repo, "rev-parse", "refs/stash").strip()

    history = await ws.op("repo_history")
    snapshot = (await ws.op("repo_snapshot"))["snapshot"]

    hashes = {commit["hash"] for commit in history["commits"]}
    assert feature_tip in hashes
    assert not {stash_tip, notes_tip} & hashes
    assert not any(
        commit["message"].startswith(("index on ", "untracked files on "))
        for commit in history["commits"]
    )
    assert len(history["stashes"]) == 1
    entry = history["stashes"][0]
    assert (entry["selector"], entry["hash"]) == ("stash@{0}", stash_tip)
    assert entry["base_hash"] == git(repo, "rev-parse", "main").strip()
    assert "stash entry" in entry["message"]
    assert snapshot["stashes"] == history["stashes"]
    assert any(ref["name"] == "origin/feature" for ref in snapshot["remote_refs"])
    later = await ws.op("repo_history", history_skip=1, history_limit=10)
    assert later["stashes"] == []


# --- batched guest reads -------------------------------------------------------


def test_snapshot_batch_matches_separate_commands(tmp_path: Path) -> None:
    """NULs, separators, Unicode and shell syntax in paths survive framing."""
    make_repo(tmp_path)
    for name in [
        "line\nbreak",
        "tab\tname",
        "quotes'\"",
        "$(touch INJECTED)",
        "é\x1e\x1f",
    ]:
        (tmp_path / name).write_text("untracked\n")
    argv = _local(snapshot_read_argv(MARKER))
    commands = _snapshot_commands(argv[-1])

    code, output = _run(argv, tmp_path)

    assert code == 0
    assert parse_git_reads(output, MARKER, count=4, stop_on_first_error=True) == [
        _run(command, tmp_path) for command in commands
    ]
    assert not (tmp_path / "INJECTED").exists()
    # A failed status stops the batch and keeps its diagnostics.
    (tmp_path / ".git").rename(tmp_path / "moved.git")
    reads = parse_git_reads(
        _run(argv, tmp_path)[1], MARKER, count=4, stop_on_first_error=True
    )
    assert len(reads) == 1
    assert reads[0][0] == 128
    assert "not a git repository" in reads[0][1]


@pytest.mark.parametrize("state", ["branch", "detached", "unborn", "not-repo"])
def test_head_batch_matches_both_commands(tmp_path: Path, state: str) -> None:
    if state in {"branch", "detached"}:
        make_repo(tmp_path)
        checkout = ["--detach"] if state == "detached" else ["-b", "f/é;$(touch_INJ)"]
        git(tmp_path, "checkout", "-q", *checkout)
    elif state == "unborn":
        git(tmp_path, "init", "-q", "-b", "main")

    code, output = _run(_local(head_read_argv(MARKER)), tmp_path)

    assert code == 0
    assert parse_git_reads(output, MARKER, count=2) == [
        _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], tmp_path),
        _run(["git", "rev-parse", "HEAD"], tmp_path),
    ]
    assert not (tmp_path / "INJ").exists()


@pytest.mark.parametrize(
    ("build", "count", "codes"),
    [(snapshot_read_argv, 4, (0, 7, 0, 0)), (head_read_argv, 2, (1, 0))],
)
def test_batches_source_credentials_and_keep_marker_literal(
    tmp_path: Path, build, count: int, codes: tuple[int, ...]
) -> None:
    """Credentials are sourced once; failures stay per read even under set -e."""
    source = tmp_path / "env file"
    source.write_text("set -e\nexport OC_TEST=synthetic\n")
    executable = tmp_path / "git"
    executable.write_text(
        '#!/bin/sh\nprintf "%s" "$OC_TEST"\n'
        'case "$1$2" in for-each-ref*) exit 7;; rev-parse--abbrev-ref) exit 1;; esac\n'
    )
    executable.chmod(0o755)
    marker = "$(touch INJECTED); ' \""
    with patch.object(
        git_commands, "GIT_SOURCE_ENV_SCRIPT", f". {shlex.quote(str(source))}; "
    ):
        argv = build(marker)
    env = {**os.environ, "PATH": str(tmp_path) + os.pathsep + os.defpath}

    code, output = _run(argv, tmp_path, env)

    assert code == 0
    assert parse_git_reads(output, marker, count=count) == [
        (read_code, "synthetic") for read_code in codes
    ]
    assert "synthetic" not in str(argv)
    assert not (tmp_path / "INJECTED").exists()


@pytest.mark.parametrize(
    ("output", "count"),
    [
        ("", 4),
        ("unframed", 4),
        (_frame([(0, "status")]), 4),
        (_frame([(0, "")] * 4)[:-1], 4),
        (_frame([(0, "")] * 4) + "extra", 4),
        (_frame([(1, "failed"), (0, "unexpected")]), 4),
        (_frame([(0, "")] * 5), 4),
        (_frame([(256, "bad")]), 4),
        (f"bad\0{MARKER}:no\0", 4),
        (f"bad\0{MARKER}:-1\0", 4),
        (f"bad\0{MARKER}:\u0661\0", 4),  # an Arabic-Indic digit one
        (f"bad\0{MARKER}:0\0" + _frame([(0, "")] * 4), 4),
        (_frame([(1, "failure")]), 2),
        (_frame([(0, "main"), (0, "head"), (0, "extra")]), 2),
    ],
)
def test_malformed_batch_output_fails_closed(output: str, count: int) -> None:
    """Truncation, extra frames or an injected boundary are never accepted."""
    with pytest.raises(GitError, match="Invalid Git snapshot"):
        parse_git_reads(output, MARKER, count=count, stop_on_first_error=count == 4)


@pytest.mark.parametrize("failed_read", [1, 2, 3])
async def test_snapshot_optional_read_failure_keeps_other_fields(
    failed_read: int,
) -> None:
    refs = FIELD_SEP.join(["refs/heads/main", "main", "b" * 40, "commit", "", "", "*"])
    reads = [
        (0, STATUS),
        (0, refs + RECORD_SEP),
        (0, "origin\n"),
        (0, "refs/remotes/origin/main\n"),
    ]
    reads[failed_read] = (1, "optional failure")
    service, _ = git_service()
    service._git_exec = AsyncMock(return_value=(0, _frame(reads)))
    service._git_merge_state = AsyncMock(return_value={})

    with _fixed_marker():
        snapshot = await service._git_repo_snapshot_no_log(
            guest_repo(root="/workspace/r")
        )

    assert snapshot["current_branch"] == "main"
    assert len(snapshot["branches"]) == (0 if failed_read == 1 else 1)
    assert snapshot["remotes"] == ([] if failed_read == 2 else ["origin"])
    assert snapshot["default_remote"] == (
        None if failed_read == 3 else "refs/remotes/origin/main"
    )
    service._git_exec.assert_awaited_once()


@pytest.mark.parametrize(
    ("reads", "branch", "head"),
    [
        ([(0, "feature\n"), (0, "b" * 40 + "\n")], "feature", "b" * 40),
        ([(0, "HEAD\n"), (0, "b" * 40 + "\n")], None, "b" * 40),
        ([(1, "file not found"), (0, "b" * 40 + "\n")], None, "b" * 40),
        ([(0, "feature\n"), (128, "fatal: unborn")], None, None),
    ],
)
async def test_list_entry_keeps_optional_read_results(
    reads: list[tuple[int, str]], branch: str | None, head: str | None
) -> None:
    service, _ = git_service()
    service._git_exec = AsyncMock(return_value=(0, _frame(reads)))
    with _fixed_marker():
        entry = await service._git_list_entry(guest_repo())
    assert (entry["current_branch"], entry["head_hash"]) == (branch, head)


@pytest.mark.parametrize(
    ("reader", "reads", "exit_code", "code"),
    [
        ("snapshot", [(129, "status failed")], 129, "git_failed"),
        ("snapshot", [(127, "git: not found")], 127, "missing_git"),
        ("snapshot", [(1, "file not found")], 1, "git_failed"),
        ("head", [(126, "git: not found"), (0, "b" * 40)], 126, "missing_git"),
        ("head", [(0, "main\n"), (127, "git: not found")], 127, "missing_git"),
    ],
)
async def test_primary_read_errors_keep_code_and_diagnostics(
    reader: str, reads: list[tuple[int, str]], exit_code: int, code: str
) -> None:
    service, _ = git_service()
    service._git_exec = AsyncMock(return_value=(0, _frame(reads)))
    read = (
        service._git_repo_snapshot_no_log
        if reader == "snapshot"
        else service._git_list_entry
    )
    with _fixed_marker(), pytest.raises(GitError) as error:
        await read(guest_repo())
    assert (error.value.code, error.value.exit_code) == (code, exit_code)
    assert error.value.stderr == reads[[c for c, _ in reads].index(exit_code)][1]
    service._git_exec.assert_awaited_once()


@pytest.mark.parametrize("reader", ["_git_repo_snapshot_no_log", "_git_list_entry"])
async def test_batch_failures_are_structured_without_retry(reader: str) -> None:
    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = TimeoutError()
    service, _ = git_service(runtime)
    with pytest.raises(GitError) as error:
        await getattr(service, reader)(guest_repo(runtime))
    assert error.value.code == "timeout"
    runtime.exec_command_wait.assert_awaited_once()

    service._git_exec = AsyncMock(return_value=(2, "shell failed"))
    with pytest.raises(GitError) as error:
        await getattr(service, reader)(guest_repo())
    assert (error.value.code, error.value.exit_code) == ("git_failed", 2)
    assert error.value.stderr == "shell failed"


# --- merge state ----------------------------------------------------------------


@pytest.mark.parametrize(
    "markers",
    [m for m in itertools.product([False, True], repeat=4) if sum(m) in (0, 1, 4)],
)
async def test_merge_state_markers_in_one_probe(
    ws: GitWorkspace, markers: tuple[bool, bool, bool, bool]
) -> None:
    make_repo(ws.root / "repo")
    names = ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD")
    for name, present in zip(names, markers, strict=True):
        if present:
            path = ws.root / "repo" / ".git" / name
            path.mkdir() if name.startswith("rebase-") else path.touch()

    state = await ws.service._git_merge_state(guest_repo(ws.runtime))

    assert state == {
        "merging": markers[0],
        "rebasing": markers[1] or markers[2],
        "cherry_picking": markers[3],
    }
    assert len(ws.runtime.calls) == 3  # rev-parse, realpath, one marker probe


async def test_merge_state_reads_the_worktree_gitdir_with_literal_paths(
    ws: GitWorkspace,
) -> None:
    name = "repo ' ; $(touch INJECTED) `touch ALSO_INJECTED`"
    main = make_repo(ws.root / name)
    git(main, "worktree", "add", "-q", "-b", "linked", str(ws.root / "linked"))
    (ws.root / name / ".git" / "MERGE_HEAD").touch()
    (ws.root / name / ".git" / "worktrees" / "linked" / "CHERRY_PICK_HEAD").touch()

    main_state = await ws.service._git_merge_state(
        guest_repo(ws.runtime, f"/workspace/{name}")
    )
    linked_state = await ws.service._git_merge_state(
        guest_repo(ws.runtime, "/workspace/linked")
    )

    assert main_state == {**NEUTRAL, "merging": True}
    assert linked_state == {**NEUTRAL, "cherry_picking": True}
    assert not list(ws.root.rglob("*INJECTED"))


@pytest.mark.parametrize(
    "responses",
    [
        [(1, "failed")],
        [(0, "relative\n")],
        [(0, "/workspace/repo/.git\n/another/path\n")],
        [(0, "/workspace/repo/.git\x00\n")],
        [(0, "/workspace/repo/.git\n"), (1, "failed")],
        [(0, "/workspace/repo/.git\n"), (0, "/outside/private.git\n")],
        [(0, "/workspace/repo/.git\n"), (0, "\n")],
        [(0, "/workspace/repo/.git\n")] * 2 + [(1, "merging\n")],
        [(0, "/workspace/repo/.git\n")] * 2 + [(0, "unexpected\n")],
    ],
)
async def test_merge_state_is_neutral_for_unverified_or_failed_probes(
    responses: list[tuple[int, str]],
) -> None:
    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = responses
    service, _ = git_service(runtime)
    assert await service._git_merge_state(guest_repo(runtime)) == NEUTRAL
    assert runtime.exec_command_wait.await_count == len(responses)


@pytest.mark.parametrize("failure", [TimeoutError, asyncio.CancelledError])
async def test_merge_state_timeout_and_cancellation_propagate(failure) -> None:
    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = [(0, "/workspace/repo/.git\n")] * 2 + [
        failure()
    ]
    service, _ = git_service(runtime)
    expected = GitError if failure is TimeoutError else asyncio.CancelledError
    with pytest.raises(expected) as error:
        await service._git_merge_state(guest_repo(runtime))
    if failure is TimeoutError:
        assert isinstance(error.value, GitError)
        assert error.value.code == "timeout"
    assert runtime.exec_command_wait.await_count == 3
