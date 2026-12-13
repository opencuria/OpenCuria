"""Working-tree operations: stage, unstage, discard, commit and stashes."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.services.git.conftest import GitWorkspace
from tests.support.git import commit_file, git, make_repo, unwrap_git_exec_argv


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


@pytest.mark.parametrize(
    "answer", ["[1]", '"ok"', "null", "not json", '{"ok": true}\nwarning: x']
)
async def test_editor_answers_that_are_no_json_object_are_a_git_failure(
    ws: GitWorkspace, repo: str, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    run = ws.runtime.exec_command_wait

    async def malformed_editor(
        instance_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        max_output: int,
    ) -> tuple[int, str]:
        argv = unwrap_git_exec_argv(command) or command
        if argv[:2] == ["python3", "-c"]:
            return 0, answer
        return await run(instance_id, command, workdir, env, max_output=max_output)

    monkeypatch.setattr(ws.runtime, "exec_command_wait", malformed_editor)

    result = await ws.op("file_content", path="README.md", revision="worktree")

    assert (result["ok"], result["code"], result["message"]) == (
        False,
        "git_failed",
        "Editor Git operation failed",
    )
