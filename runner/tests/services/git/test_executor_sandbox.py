"""Repository containment: git metadata must stay under /workspace.

Unsafe repositories reject with ``unsafe_repository`` (never echoing the
external path), run no data command after the metadata probes, and are
omitted from discovery while safe repositories stay listed.
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from src.services.git import executor as git_executor
from src.services.git.protocol import GitError
from tests.services.git.conftest import GitWorkspace
from tests.support.git import git, git_service, guest_repo, make_repo

COMBINED_PROBE = [
    "git",
    "rev-parse",
    "--path-format=absolute",
    "--show-toplevel",
    "--absolute-git-dir",
    "--git-common-dir",
]


def _ran_data_command(argvs: list[list[str]]) -> bool:
    for argv in argvs:
        if argv[3:4] == ["opencuria-git-snapshot"]:
            return True
        if argv[:1] == ["git"] and argv[1:2] in (["status"], ["diff"], ["add"]):
            return True
    return False


def _external_gitdir(ws: GitWorkspace, ext: Path) -> list[str]:
    git(
        ext,
        "init",
        "-q",
        "-b",
        "main",
        "--separate-git-dir",
        str(ext / "x.git"),
        str(ws.root / "evil"),
    )
    return [str(ext)]


def _external_main_worktree(ws: GitWorkspace, ext: Path) -> list[str]:
    main = make_repo(ext / "emain")
    git(main, "worktree", "add", "-q", str(ws.root / "evil"))
    return [str(ext)]


def _symlinked_git_dir(ws: GitWorkspace, ext: Path) -> list[str]:
    git(ws.root, "init", "-q", "-b", "main", "evil")
    shutil.rmtree(ws.root / "evil" / ".git")
    (ws.root / "evil" / ".git").symlink_to(ext)
    return [str(ext)]


def _symlinked_repo(ws: GitWorkspace, ext: Path) -> list[str]:
    git(ext, "init", "-q", "-b", "main", "realrepo")
    (ws.root / "evil").symlink_to(ext / "realrepo")
    return [str(ext)]


@pytest.mark.parametrize(
    ("setup", "codes"),
    [
        (_external_gitdir, {"unsafe_repository"}),
        (_external_main_worktree, {"unsafe_repository"}),
        # git itself refuses a symlinked .git directory.
        (_symlinked_git_dir, {"unsafe_repository", "not_a_repo"}),
        (_symlinked_repo, {"unsafe_repository"}),
    ],
)
async def test_escaping_metadata_is_rejected_and_omitted(
    ws: GitWorkspace, tmp_path_factory: pytest.TempPathFactory, setup, codes
) -> None:
    make_repo(ws.root / "good")
    markers = setup(ws, tmp_path_factory.mktemp("oc-ext"))

    for operation, args in (("working_diff", {}), ("stage", {"paths": ["f.txt"]})):
        start = len(ws.runtime.calls)
        result = await ws.op(operation, "evil", **args)
        assert not result["ok"]
        assert result["code"] in codes
        assert all(marker not in str(result) for marker in markers)
        assert not _ran_data_command(ws.argv_since(start))

    listed = await ws.op("list_repos", None)
    assert [repo["path"] for repo in listed["repos"]] == ["/workspace/good"]


async def test_internal_worktrees_and_submodules_are_accepted(ws: GitWorkspace) -> None:
    main = make_repo(ws.root / "main")
    git(main, "worktree", "add", "-q", str(ws.root / "wt"))
    make_repo(ws.root / "subsrc")
    git(
        main,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(ws.root / "subsrc"),
        "sub",
    )
    git(main, "commit", "-qm", "add sub")

    for repo in ("main", "wt", "main/sub"):
        assert (await ws.op("working_diff", repo))["ok"], repo
    listed = await ws.op("list_repos", None)
    assert {"/workspace/main", "/workspace/wt", "/workspace/main/sub"} <= {
        repo["path"] for repo in listed["repos"]
    }


@pytest.mark.parametrize(
    ("repo", "code"),
    [
        ("/etc/passwd", "not_a_repo"),
        ("/workspace/plain", "not_a_repo"),
        ("/workspace/repo/sub", "not_a_repo"),
    ],
)
async def test_explicit_roots_must_be_repository_roots(
    ws: GitWorkspace, repo: str, code: str
) -> None:
    make_repo(ws.root / "repo")
    (ws.root / "repo" / "sub").mkdir()
    (ws.root / "plain").mkdir()
    result = await ws.service.execute_git_operation(
        ws.workspace_id, "working_diff", repo, {}
    )
    assert (result["ok"], result["code"]) == (False, code)
    if repo == "/etc/passwd":
        assert not any("rev-parse" in argv for argv in ws.argv_since(0))


@pytest.mark.parametrize(
    "output",
    [
        "",
        "/workspace/repo\n/workspace/repo/.git\n",
        "/workspace/repo\n/workspace/repo/.git\n/workspace/repo/.git\n/extra\n",
        "/workspace/other\n/workspace/repo/.git\n/workspace/repo/.git\n",
        "relative\n/workspace/repo/.git\n/workspace/repo/.git\n",
        "/workspace/repo\n\n/workspace/repo/.git\n",
        "/workspace/repo\n/workspace/repo/.git\nrelative\n",
        "/workspace/repo\x00\n/workspace/repo/.git\n/workspace/repo/.git\n",
    ],
)
async def test_malformed_metadata_probe_fails_closed(output: str) -> None:
    runtime = AsyncMock()
    runtime.exec_command_wait.return_value = (0, output)
    service, _ = git_service(runtime)

    with pytest.raises(GitError) as error:
        await service._git_verify_repo_root(
            guest_repo(runtime).guest, "/workspace/repo"
        )

    assert error.value.code == "not_a_repo"
    assert runtime.exec_command_wait.await_count == 1


async def test_distinct_external_common_dir_is_unsafe() -> None:
    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = [
        (0, "/workspace/repo\n/workspace/repo/.git\n/outside/private.git\n"),
        (0, "/workspace/repo/.git\n"),
        (0, "/outside/private.git\n"),
    ]
    service, _ = git_service(runtime)

    with pytest.raises(GitError) as error:
        await service._git_verify_repo_root(
            guest_repo(runtime).guest, "/workspace/repo"
        )

    assert error.value.code == "unsafe_repository"
    assert "/outside" not in str(error.value)


@pytest.mark.parametrize(
    ("failing", "code"),
    [("/workspace/repo", "not_a_repo"), ("/workspace/repo/.git", "unsafe_repository")],
)
async def test_realpath_failures_fail_closed(
    ws: GitWorkspace, failing: str, code: str
) -> None:
    make_repo(ws.root / "repo")
    original = ws.runtime.exec_command_wait

    async def exec_command_wait(instance_id, command, *args, **kwargs):
        if command[:2] == ["realpath", "-m"] and command[2] == failing:
            return 1, ""
        return await original(instance_id, command, *args, **kwargs)

    ws.runtime.exec_command_wait = exec_command_wait
    result = await ws.op("working_diff")
    assert (result["ok"], result["code"]) == (False, code)
    assert not _ran_data_command(ws.argv_since(0))


@pytest.mark.parametrize("failure", [TimeoutError, asyncio.CancelledError])
async def test_probe_failure_starts_no_follow_up_command(failure) -> None:
    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = failure()
    service, _ = git_service(runtime)

    with pytest.raises(GitError if failure is TimeoutError else failure) as error:
        await service._git_verify_repo_root(
            guest_repo(runtime).guest, "/workspace/repo"
        )

    if failure is TimeoutError:
        assert error.value.code == "timeout"
    assert runtime.exec_command_wait.await_count == 1


async def test_metadata_resolution_budget(ws: GitWorkspace) -> None:
    """One combined probe plus one realpath per distinct metadata directory."""
    make_repo(ws.root / "main")
    git(ws.root / "main", "worktree", "add", "-q", str(ws.root / "linked"))

    assert (
        await ws.service._git_verify_repo_root(
            guest_repo(ws.runtime).guest, "/workspace/main"
        )
        == "/workspace/main"
    )
    assert ws.argv_since(0) == [
        COMBINED_PROBE,
        ["realpath", "-m", "/workspace/main/.git"],
    ]

    ws.runtime.calls.clear()
    await ws.service._git_verify_repo_root(
        guest_repo(ws.runtime).guest, "/workspace/linked"
    )
    assert [argv[2] for argv in ws.argv_since(0) if argv[0] == "realpath"] == [
        "/workspace/main/.git/worktrees/linked",
        "/workspace/main/.git",
    ]


async def test_discovery_rechecks_metadata_on_every_poll(
    ws: GitWorkspace, tmp_path_factory: pytest.TempPathFactory
) -> None:
    make_repo(ws.root / "repo")
    assert len((await ws.op("list_repos", None))["repos"]) == 1

    external = tmp_path_factory.mktemp("outside") / "repo.git"
    (ws.root / "repo" / ".git").rename(external)
    (ws.root / "repo" / ".git").symlink_to(external, target_is_directory=True)
    result = await ws.op("list_repos", None)

    assert result["ok"]
    assert result["repos"] == []


async def test_discovery_cap_counts_only_verified_roots(
    ws: GitWorkspace,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unsafe candidate inside the cap must not hide a later safe root."""
    make_repo(ws.root)
    for index in range(4):
        make_repo(ws.root / f"repo-{index:02d}")
    external = tmp_path_factory.mktemp("outside") / f"{uuid.uuid4().hex}.git"
    (ws.root / "repo-00" / ".git").rename(external)
    (ws.root / "repo-00" / ".git").symlink_to(external, target_is_directory=True)
    monkeypatch.setattr(git_executor, "GIT_DISCOVERY_MAX_REPOS", 3)

    result = await ws.op("list_repos", None)

    assert [repo["path"] for repo in result["repos"]] == [
        "/workspace",
        "/workspace/repo-01",
        "/workspace/repo-02",
    ]
    assert str(external) not in str(result)
    assert ["realpath", "-m", "/workspace/repo-03"] not in ws.argv_since(0)


async def test_guest_transport_failure_is_not_a_git_failure() -> None:
    refused = RuntimeError("open failed")
    runtime = AsyncMock()
    runtime.exec_command_wait.side_effect = refused
    runtime.is_transport_failure = lambda error: error is refused
    service, workspace_id = git_service(runtime)

    payload = await service.execute_git_operation(workspace_id, "list_repos")

    assert payload["code"] == "workspace_unreachable"
    assert "open failed" not in payload["message"]
    runtime.is_transport_failure = lambda error: False
    payload = await service.execute_git_operation(workspace_id, "list_repos")
    assert payload["code"] == "git_failed"
