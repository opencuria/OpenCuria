"""Parallel reads stay bounded, ordered and leak no task, slot or repo lock."""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Literal

import pytest

from src.models import WorkspaceInfo
from src.services.capture_fence import CaptureFence
from src.services.git import executor as git_executor
from src.services.git.protocol import GitError
from src.services.git.service import GitService
from tests.support.git import FakeGitRuntime, git_service, make_repo

#: discovery: realpath of each candidate; head: per-repo HEAD batch;
#: untracked: one ``git diff --no-index`` per untracked file.
PHASES = ("discovery", "head", "untracked")


class HeldRuntime(FakeGitRuntime):
    """Hold the reads of one phase at a barrier and observe their lifetimes."""

    def __init__(self, root: Path, phase: str) -> None:
        super().__init__(root)
        self.phase = phase
        self.release = asyncio.Event()
        self.four_active = asyncio.Event()
        # The first (slow) read of a batch finishes only after the second.
        self.second_finished = asyncio.Event()
        self.started: list[str] = []
        self.finished: list[str] = []
        self.active = 0
        self.peak = 0
        self.fail = False

    def _held_key(self, command: list[str], workdir: str | None) -> str | None:
        if self.phase == "discovery" and command[:2] == ["realpath", "-m"]:
            path = command[2]
            if path.startswith("/workspace/repo-") and not path.endswith("/.git"):
                return path
        if self.phase == "head" and command[3:4] == ["opencuria-git-head"]:
            return str(workdir)
        if self.phase == "untracked" and "--no-index" in command:
            return command[-1]
        return None

    async def exec_command_wait(
        self, instance_id, command, workdir=None, env=None, *, max_output: int
    ):
        key = self._held_key(list(command), workdir)
        if key is None:
            return await super().exec_command_wait(
                instance_id, command, workdir, env, max_output=max_output
            )
        self.started.append(key)
        self.active += 1
        self.peak = max(self.peak, self.active)
        if self.active == 4:
            self.four_active.set()
        slow = key.endswith(("repo-00", "00 slow.txt"))
        second = key.endswith(("repo-01", "01.txt"))
        try:
            await self.release.wait()
            if slow:
                await self.second_finished.wait()
            if self.fail and (slow or second):
                if self.phase == "discovery":
                    raise RuntimeError(f"failed {key}")
                raise GitError("git_failed", f"failed {key}")
            if key.endswith("08 unreadable.txt"):
                return 2, "unreadable file"
            return await super().exec_command_wait(
                instance_id, command, workdir, env, max_output=max_output
            )
        finally:
            self.active -= 1
            self.finished.append(key)
            if second:
                self.second_finished.set()


@pytest.fixture(autouse=True)
def _isolated_git(git_env: None) -> None:
    """Scratch repositories never read the host's Git configuration."""


@pytest.fixture(params=PHASES)
def held(request: pytest.FixtureRequest, tmp_path: Path):
    """Eight repos (list phases) or nine untracked files (two batches of four)."""
    phase = request.param
    if phase == "untracked":
        for name in ("repo", "other"):
            repo = Path(make_repo(tmp_path / name))
            for index in range(9):
                filename = {0: "00 slow.txt", 8: "08 unreadable.txt"}.get(
                    index, f"{index:02d}.txt"
                )
                (repo / filename).write_bytes(
                    b"\x00\xff" if index == 7 else f"file {index}\nline\n".encode()
                )
    else:
        for index in range(8):
            make_repo(tmp_path / f"repo-{index:02d}")
    runtime = HeldRuntime(tmp_path, phase)
    service, workspace_id = git_service(runtime)

    def operation(repo: str = "repo"):
        if phase == "untracked":
            return service.execute_git_operation(
                workspace_id, "working_diff", f"/workspace/{repo}", {}
            )
        return service.execute_git_operation(workspace_id, "list_repos")

    return runtime, service, operation


async def _settle(*tasks: asyncio.Task[object] | None) -> None:
    pending = [task for task in tasks if task is not None]
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def test_parallel_reads_are_bounded_and_keep_wire_order(held) -> None:
    runtime, _, operation = held
    task = asyncio.create_task(operation())
    try:
        await asyncio.wait_for(runtime.four_active.wait(), 5)
        assert len(runtime.started) == 4  # Later batches have no tasks yet.
        runtime.release.set()
        result = await asyncio.wait_for(task, 5)
    finally:
        runtime.release.set()
        await _settle(task)
    assert result["ok"], result
    assert runtime.active == 0
    assert runtime.peak == 4
    first, second = sorted(runtime.started)[:2]
    assert runtime.finished.index(second) < runtime.finished.index(first)
    if runtime.phase == "untracked":
        rows = result["diff"]["unstaged"]
        assert [row["new_path"] for row in rows] == sorted(runtime.started)
        assert "+file 0" in rows[0]["patch"]
        assert rows[7]["binary"]
        assert "patch" not in rows[8]
        assert rows[8]["additions"] == 0
    else:
        assert [row["path"] for row in result["repos"]] == sorted(runtime.started)


async def test_failure_drains_the_batch_and_reports_the_first_error(held) -> None:
    runtime, _, operation = held
    runtime.fail = True
    runtime.release.set()
    result = await asyncio.wait_for(operation(), 5)
    first = sorted(runtime.started)[0]
    prefix = "RuntimeError: " if runtime.phase == "discovery" else ""
    assert (result["ok"], result["message"]) == (False, f"{prefix}failed {first}")
    assert len(runtime.started) == len(runtime.finished) == 4
    runtime.fail = False
    assert (await operation())["ok"]


@pytest.mark.parametrize("termination", ["cancel", "timeout"])
async def test_terminated_batch_releases_tasks_slots_and_locks(
    held, monkeypatch: pytest.MonkeyPatch, termination: str
) -> None:
    runtime, _, operation = held
    if termination == "timeout":
        monkeypatch.setattr(git_executor, "GIT_READ_TIMEOUT_S", 0.5)
    task = asyncio.create_task(operation())
    try:
        await asyncio.wait_for(runtime.four_active.wait(), 5)
        if termination == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await asyncio.wait_for(task, 5)
            # Discovery skips timed-out candidates; the other reads fail.
            assert result["ok"] is (runtime.phase == "discovery")
        assert runtime.active == 0
        assert len(runtime.started) == len(runtime.finished)
        runtime.release.set()
        assert (await operation())["ok"]
    finally:
        runtime.release.set()
        await _settle(task)


async def test_read_budget_is_shared_across_requests(held) -> None:
    """A queued request cannot leak slots or disturb the active reads."""
    runtime, service, operation = held
    queued = asyncio.Event()

    class ObservedSemaphore(asyncio.Semaphore):
        async def acquire(self) -> Literal[True]:
            if self.locked():
                queued.set()
            return await super().acquire()

    slots = (
        service._untracked_diff_slots
        if runtime.phase == "untracked"
        else service._git_list_slots
    )
    slots._slots["instance-1"] = ObservedSemaphore(4)
    first = asyncio.create_task(operation())
    second = None
    try:
        await asyncio.wait_for(runtime.four_active.wait(), 5)
        second = asyncio.create_task(operation("other"))
        await asyncio.wait_for(queued.wait(), 5)
        assert runtime.active == 4
        assert len(runtime.started) == 4
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        assert runtime.active == 4
        runtime.release.set()
        assert (await asyncio.wait_for(first, 5))["ok"]
        assert (await operation("other"))["ok"]
        assert runtime.active == 0
        assert runtime.peak == 4
    finally:
        runtime.release.set()
        await _settle(first, second)


async def test_a_guest_that_answers_slowly_keeps_no_other_one_waiting(held) -> None:
    """Each guest has a budget of its own; one may hold its reads for minutes."""
    runtime, _service, _operation = held
    guests = {uuid.uuid4(): f"instance-{index}" for index in (1, 2)}
    healthy = FakeGitRuntime(runtime.workspace_root)
    service = GitService(
        lambda workspace: WorkspaceInfo(workspace, guests[workspace], "running"),
        lambda workspace: runtime if guests[workspace] == "instance-1" else healthy,
    )

    def operation(workspace: uuid.UUID):
        if runtime.phase == "untracked":
            return service.execute_git_operation(
                workspace, "working_diff", "/workspace/repo", {}
            )
        return service.execute_git_operation(workspace, "list_repos")

    slow, other = guests
    waiting = asyncio.create_task(operation(slow))
    try:
        await asyncio.wait_for(runtime.four_active.wait(), 5)
        assert (await asyncio.wait_for(operation(other), 5))["ok"]
        assert not waiting.done()
    finally:
        runtime.release.set()
        await _settle(waiting)


async def test_capture_waits_until_every_child_read_settles(tmp_path: Path) -> None:
    for index in range(8):
        make_repo(tmp_path / f"repo-{index:02d}")
    runtime = HeldRuntime(tmp_path, "head")
    service, workspace_id = git_service(runtime)
    fence = service.capture_fence = CaptureFence()
    runtime.fail = True
    task = asyncio.create_task(
        service.execute_git_operation(workspace_id, "list_repos")
    )
    drain = None
    try:
        await asyncio.wait_for(runtime.four_active.wait(), 5)
        async with fence.capture(workspace_id):
            drain = asyncio.create_task(fence.drain(workspace_id))
            with pytest.raises(RuntimeError, match="capturing image"):
                await service.execute_git_operation(workspace_id, "list_repos")
            assert not drain.done()
            runtime.release.set()
            assert not (await asyncio.wait_for(task, 5))["ok"]
            await asyncio.wait_for(drain, 5)
            assert runtime.active == 0
    finally:
        runtime.release.set()
        await _settle(task, drain)


@pytest.mark.parametrize(
    ("operation", "batch"),
    [
        ("list_repos", "opencuria-git-head"),
        ("repo_snapshot", "opencuria-git-snapshot"),
        ("working_diff", "diff"),
    ],
)
async def test_cancelled_read_releases_the_repo_lock_for_queued_reads(
    tmp_path: Path, operation: str, batch: str
) -> None:
    make_repo(tmp_path / "repo")
    (tmp_path / "repo" / "README.md").write_text("changed\n")
    entered = asyncio.Event()
    batches = 0

    class FirstBatchBlocks(FakeGitRuntime):
        async def exec_command_wait(
            self, instance_id, command, workdir=None, env=None, *, max_output: int
        ):
            nonlocal batches
            if batch in command[3:6]:
                batches += 1
                if batches == 1:
                    entered.set()
                    await asyncio.Event().wait()
            return await super().exec_command_wait(
                instance_id, command, workdir, env, max_output=max_output
            )

    service, workspace_id = git_service(FirstBatchBlocks(tmp_path))
    repo = None if operation == "list_repos" else "/workspace/repo"

    def run():
        return service.execute_git_operation(workspace_id, operation, repo, {})

    first = asyncio.create_task(run())
    second = None
    try:
        await asyncio.wait_for(entered.wait(), 5)
        second = asyncio.create_task(run())
        lock = await service._git_lock(workspace_id, "/workspace/repo")
        assert lock.locked()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert (await asyncio.wait_for(second, 5))["ok"]
        assert batches == 2
        assert not lock.locked()
    finally:
        await _settle(first, second)


async def test_operations_on_one_repo_are_serialised(tmp_path: Path) -> None:
    make_repo(tmp_path / "repo")
    runtime = FakeGitRuntime(tmp_path)
    runtime.hold_release = asyncio.Event()
    service, workspace_id = git_service(runtime)

    def diff():
        return service.execute_git_operation(
            workspace_id, "working_diff", "/workspace/repo", {}
        )

    tasks = [asyncio.create_task(diff()), asyncio.create_task(diff())]
    await asyncio.sleep(0.2)
    assert runtime.max_entered == 1
    runtime.hold_release.set()
    assert all(result["ok"] for result in await asyncio.gather(*tasks))
