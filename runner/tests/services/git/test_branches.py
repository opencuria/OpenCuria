"""Mutating operations return a fresh snapshot and map conflicts to codes."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.services.git.conftest import GitWorkspace
from tests.support.git import commit_file, git, make_repo


@pytest.fixture
def repo(ws: GitWorkspace) -> str:
    return make_repo(ws.root / "repo")


async def test_branch_lifecycle_and_guards(ws: GitWorkspace, repo: str) -> None:
    created = await ws.op("create_branch", branch="feature/a")
    assert "feature/a" in {b["name"] for b in created["snapshot"]["branches"]}
    checked = await ws.op("checkout_branch", branch="feature/a")
    assert checked["snapshot"]["current_branch"] == "feature/a"
    renamed = await ws.op("rename_branch", new_branch="feature/b")
    assert renamed["snapshot"]["current_branch"] == "feature/b"
    assert (await ws.op("delete_branch", branch="feature/b"))[
        "code"
    ] == "current_branch"
    await ws.op("checkout_branch", branch="main")
    deleted = await ws.op("delete_branch", branch="feature/b")
    assert "feature/b" not in {b["name"] for b in deleted["snapshot"]["branches"]}

    start = len(ws.runtime.calls)
    assert not (await ws.op("create_branch", branch="-evil"))["ok"]
    assert not any("-evil" in argv for argv in ws.argv_since(start))

    head = git(repo, "rev-parse", "HEAD").strip()
    detached = await ws.op("checkout_commit", commit=head)
    assert (
        detached["snapshot"]["current_branch"],
        detached["snapshot"]["head_hash"],
    ) == (
        None,
        head,
    )


@pytest.mark.parametrize("conflict", [False, True])
async def test_merge_into_current(ws: GitWorkspace, repo: str, conflict: bool) -> None:
    git(repo, "checkout", "-q", "-b", "side")
    commit_file(repo, "README.md" if conflict else "side.txt", "# side\n", "side")
    git(repo, "checkout", "-q", "main")
    if conflict:
        commit_file(repo, "README.md", "# main\n", "main")

    merged = await ws.op("merge_into_current", branch="side")

    if conflict:
        assert (merged["ok"], merged["code"], merged["conflict"]) == (
            False,
            "conflict",
            True,
        )
        assert "snapshot" in merged
        assert (await ws.op("merge_abort"))["ok"]
    else:
        assert merged["ok"]
        assert not merged.get("conflict")
        assert (ws.root / "repo" / "side.txt").exists()


@pytest.mark.parametrize("conflict", [False, True])
async def test_merge_current_into_target(
    ws: GitWorkspace, repo: str, conflict: bool
) -> None:
    git(repo, "checkout", "-q", "-b", "target")
    if conflict:
        commit_file(repo, "README.md", "# target\n", "target change")
    git(repo, "checkout", "-q", "main")
    commit_file(repo, "README.md" if conflict else "main.txt", "# main\n", "main")

    result = await ws.op("merge_current_into", target="target")

    assert result["ok"] is not conflict
    assert bool(result.get("stayed_on_target")) is conflict
    current = git(repo, "branch", "--show-current").strip()
    assert current == ("target" if conflict else "main")


@pytest.fixture
def remotes(ws: GitWorkspace, repo: str) -> str:
    for name in ("origin", "fork"):
        git(ws.root, "init", "-q", "--bare", f"{name}.git")
        git(repo, "remote", "add", name, str(ws.root / f"{name}.git"))
    return repo


@pytest.mark.parametrize(
    ("upstream", "args", "argv"),
    [
        ("fork", {}, ["git", "push"]),
        (None, {}, ["git", "push", "-u", "origin", "main"]),
        ("fork", {"remote": "fork"}, ["git", "push", "fork"]),
        (
            "fork",
            {"remote": "origin", "set_upstream": True},
            ["git", "push", "-u", "origin", "main"],
        ),
    ],
)
async def test_push_respects_or_sets_the_upstream(
    ws: GitWorkspace,
    remotes: str,
    upstream: str | None,
    args: dict[str, Any],
    argv: list[str],
) -> None:
    if upstream:
        git(remotes, "push", "-q", "-u", upstream, "main")

    assert (await ws.op("push", **args))["ok"]

    assert [a for a in ws.argv_since(0) if a[:2] == ["git", "push"]] == [argv]
    if "-u" in argv:
        tracking = git(
            remotes, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"
        )
        assert tracking.strip() == "origin/main"


async def test_network_operations_with_a_local_remote(
    ws: GitWorkspace, remotes: str
) -> None:
    git(remotes, "push", "-q", "-u", "origin", "main")
    commit_file(remotes, "more.txt", "more\n", "more")
    for operation in ("fetch", "push", "pull", "sync"):
        assert (await ws.op(operation))["ok"], operation

    git(remotes, "checkout", "-q", "-b", "lonely")
    assert (await ws.op("pull"))["code"] == "no_upstream"
    git(remotes, "checkout", "-q", "--detach")
    assert (await ws.op("push"))["code"] == "detached_head"


@pytest.fixture
def clone(ws: GitWorkspace) -> str:
    origin = make_repo(ws.root / "origin")
    for branch in ("shared", "feat/nested"):
        git(origin, "checkout", "-q", "-b", branch, "main")
        commit_file(origin, "README.md", f"# {branch}\n", branch)
    git(origin, "checkout", "-q", "main")
    git(ws.root, "clone", "-q", "origin", "clone")
    return str(ws.root / "clone")


async def test_checkout_remote_branch(ws: GitWorkspace, clone: str) -> None:
    for ref, local in (
        ("origin/shared", "shared"),
        ("origin/feat/nested", "feat/nested"),
    ):
        result = await ws.op("checkout_remote_branch", "clone", remote_ref=ref)
        assert result["snapshot"]["current_branch"] == local
        assert result["snapshot"]["head_hash"] == git(clone, "rev-parse", ref).strip()
    again = await ws.op("checkout_remote_branch", "clone", remote_ref="origin/shared")
    assert again["snapshot"]["current_branch"] == "shared"
    named = await ws.op(
        "checkout_remote_branch", "clone", remote_ref="origin/shared", local_name="copy"
    )
    assert named["snapshot"]["current_branch"] == "copy"


async def test_checkout_remote_branch_failures(ws: GitWorkspace, clone: str) -> None:
    missing = await ws.op("checkout_remote_branch", "clone", remote_ref="origin/nope")
    assert missing["code"] == "unknown_branch"
    for bad in ("noslash", "-origin/x", "", "origin/"):
        start = len(ws.runtime.calls)
        result = await ws.op("checkout_remote_branch", "clone", remote_ref=bad)
        assert result["code"] == "invalid_argument", bad
        assert not any(argv[:2] == ["git", "fetch"] for argv in ws.argv_since(start))
    await asyncio.to_thread(Path(clone, "README.md").write_text, "# dirty-local\n")
    dirty = await ws.op("checkout_remote_branch", "clone", remote_ref="origin/shared")
    assert dirty["code"] == "dirty_worktree"
