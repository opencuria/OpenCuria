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


def _write(ws: GitWorkspace, name: str, content: str = "x\n") -> Path:
    path = ws.root / "repo" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


async def test_stage_unstage_discard_and_commit(ws: GitWorkspace, repo: str) -> None:
    _write(ws, "work.txt")
    staged = await ws.op("stage", paths=["work.txt"])
    assert next(c for c in staged["snapshot"]["changes"] if c["path"] == "work.txt")[
        "staged"
    ]
    unstaged = await ws.op("unstage", paths=["work.txt"])
    assert not next(
        c for c in unstaged["snapshot"]["changes"] if c["path"] == "work.txt"
    )["staged"]

    _write(ws, "README.md", "# dirty\n")
    for name in ("a.txt", "nested/c.txt"):
        _write(ws, name)
    discarded = await ws.op("discard", paths=["README.md", "a.txt", "nested/c.txt"])
    assert (ws.root / "repo" / "README.md").read_text() == "# test\n"
    assert not (ws.root / "repo" / "a.txt").exists()
    assert [c["path"] for c in discarded["snapshot"]["changes"]] == ["work.txt"]
    cleans = [argv for argv in ws.argv_since(0) if argv[:2] == ["git", "clean"]]
    assert cleans == [["git", "clean", "-f", "--", "a.txt", "nested/c.txt"]]

    evil = "fix '; rm -rf /; echo '"
    await ws.op("stage", paths=["work.txt"])
    committed = await ws.op(
        "commit", message=evil, author_name="T", author_email="t@example.com"
    )
    assert committed["ok"]
    assert git(repo, "log", "-1", "--format=%s").strip() == evil


@pytest.mark.parametrize(
    ("repo_name", "repo_email", "author"),
    [
        ("Repo Name", None, "Repo Name\x00fallback@example.com"),
        (None, "repo@example.com", "Fallback Name\x00repo@example.com"),
        ("Repo Name", "repo@example.com", "Repo Name\x00repo@example.com"),
        (None, None, "Fallback Name\x00fallback@example.com"),
    ],
)
async def test_commit_identity_only_fills_missing_repo_config(
    ws: GitWorkspace, repo_name: str | None, repo_email: str | None, author: str
) -> None:
    repo = ws.root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    for key, value in (("user.name", repo_name), ("user.email", repo_email)):
        if value is not None:
            git(repo, "config", key, value)
    _write(ws, "next.txt")
    await ws.op("stage", paths=["next.txt"])

    result = await ws.op(
        "commit",
        message="identity check",
        author_name="Fallback Name",
        author_email="fallback@example.com",
    )

    assert result["ok"], result
    assert (
        git(repo, "show", "--no-patch", "--format=%an%x00%ae", "HEAD").strip() == author
    )
    commit = next(argv for argv in ws.argv_since(0) if "commit" in argv[:6])
    assert ("user.name=Fallback Name" in commit) is (repo_name is None)
    assert ("user.email=fallback@example.com" in commit) is (repo_email is None)


async def test_unstage_in_unborn_repo_keeps_the_file(ws: GitWorkspace) -> None:
    repo = ws.root / "fresh"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n")
    assert (await ws.op("stage", "fresh", paths=["a.txt"]))["ok"]
    original = ws.runtime.exec_command_wait

    async def localized_diagnostic(instance_id, command, *args, **kwargs):
        # The unborn fallback must key on the exit status, not English text.
        if "restore" in command and "--staged" in command:
            return 128, "fatal: invalid reference: HEAD"
        return await original(instance_id, command, *args, **kwargs)

    ws.runtime.exec_command_wait = localized_diagnostic
    unstaged = await ws.op("unstage", "fresh", paths=["a.txt"])

    assert unstaged["ok"], unstaged
    assert (repo / "a.txt").read_text() == "a\n"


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


def _stash(repo: str, content: str, message: str) -> None:
    Path(repo, "README.md").write_text(content)
    git(repo, "stash", "push", "-q", "-m", message)


async def test_stash_apply_pop_drop_and_branch(ws: GitWorkspace, repo: str) -> None:
    _stash(repo, "# one\n", "entry one")
    _stash(repo, "# two\n", "entry two")

    applied = await ws.op("stash_apply", stash="stash@{0}")
    assert await asyncio.to_thread(Path(repo, "README.md").read_text) == "# two\n"
    assert len(applied["snapshot"]["stashes"]) == 2
    git(repo, "checkout", "-q", "--", "README.md")
    popped = await ws.op("stash_pop", stash="stash@{0}")
    assert await asyncio.to_thread(Path(repo, "README.md").read_text) == "# two\n"
    assert [s["message"] for s in popped["snapshot"]["stashes"]] == [
        "On main: entry one"
    ]
    git(repo, "checkout", "-q", "--", "README.md")
    _stash(repo, "# three\n", "entry three")
    dropped = await ws.op("stash_drop", stash="stash@{0}")
    assert len(dropped["snapshot"]["stashes"]) == 1
    branched = await ws.op("stash_branch", stash="stash@{0}", branch="from-stash")
    assert branched["snapshot"]["current_branch"] == "from-stash"
    assert branched["snapshot"]["stashes"] == []


async def test_stash_validation_and_conflict(ws: GitWorkspace, repo: str) -> None:
    for operation in ("stash_apply", "stash_pop", "stash_drop"):
        result = await ws.op(operation, stash="stash@{0}; rm -rf /")
        assert result["code"] == "invalid_argument"
    assert not (await ws.op("stash_branch", stash="stash@{0}", branch=""))["ok"]

    _stash(repo, "# stashed\n", "conflict entry")
    commit_file(repo, "README.md", "# divergent\n", "divergent")
    await asyncio.to_thread(Path(repo, "README.md").write_text, "# local\n")
    result = await ws.op("stash_pop", stash="stash@{0}")
    assert (result["ok"], result["code"], result["conflict"]) == (
        False,
        "conflict",
        True,
    )
    assert "stash@{0}" in [s["selector"] for s in result["snapshot"]["stashes"]]
