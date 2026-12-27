"""Plugin setups run in workspaces: executor, background worker, chat-start gate."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any, cast

import pytest

from apps.harness import plugin_setup
from apps.harness.access.base import ExecResult, RunnerAccessorError, WorkspaceAccessor
from apps.harness.access.guest import WINDOWS_GUEST
from apps.harness.plugin_setup import (
    SETUP_DIR,
    PluginSetupExecutor,
    PluginSetupWorker,
    settle_setups,
)
from apps.plugins.services.setups import PluginSetupService, SetupJob
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from tests.apps.harness.support.fakes import FakeAccessor
from tests.apps.harness.support.helpers import poll_until

WORKSPACE = uuid.UUID("11111111-1111-4111-8111-111111111111")
PLUGIN = uuid.UUID("22222222-2222-4222-8222-222222222222")


def _job(**changes: Any) -> SetupJob:
    values: dict[str, Any] = {
        "workspace_id": WORKSPACE,
        "plugin_id": PLUGIN,
        "plugin_name": "Documents",
        "plugin_slug": "documents",
        "guest_os": "linux",
        "script": "echo ready\n",
        "timeout_seconds": 120,
        "env": {"OPENCURIA_SETTING_REGION": "eu"},
        "stamp": "a" * 64,
    }
    values.update(changes)
    return SetupJob(**values)


@dataclass
class FakeService:
    """Records claims and outcomes like PluginSetupService."""

    claims: bool = True
    claimed: list[SetupJob] = field(default_factory=list[SetupJob])
    finished: list[tuple[int | None, str]] = field(
        default_factory=list[tuple[int | None, str]]
    )
    rows: list[Any] = field(default_factory=list[Any])
    postponed: list[tuple[uuid.UUID, uuid.UUID]] = field(
        default_factory=list[tuple[uuid.UUID, uuid.UUID]]
    )

    def claim(self, job: SetupJob) -> bool:
        self.claimed.append(job)
        return self.claims

    def finish(self, job: SetupJob, *, exit_code: int | None, log_text: str) -> bool:
        del job
        self.finished.append((exit_code, log_text))
        return exit_code == 0

    def due_rows(self) -> list[Any]:
        return list(self.rows)

    def postpone(self, workspace_id: uuid.UUID, plugin_id: uuid.UUID) -> None:
        self.postponed.append((workspace_id, plugin_id))


class RecordingAccessor(FakeAccessor):
    """Records writes and commands; answers with a canned result or error."""

    def __init__(self, result: ExecResult | None = None, *, raises: bool = False):
        super().__init__(str(WORKSPACE), exec_result=result)
        self.commands: list[tuple[Any, ...]] = []
        self.raises = raises

    async def write_file(self, path: str, content: bytes, mode: int = 0o644) -> None:
        self.written[path] = content
        self.files[path] = content
        assert mode == 0o700

    async def _answer(self, call: tuple[Any, ...]) -> ExecResult:
        self.commands.append(call)
        if self.raises:
            raise RunnerAccessorError("harness:exec_wait failed: gone")
        assert self.exec_result is not None
        return self.exec_result

    def exec_wait(self, command, workdir="/workspace", env=None, timeout=None):
        return self._answer((command, workdir, env, timeout))


def _svc(service: FakeService) -> PluginSetupService:
    return cast(PluginSetupService, service)


def _rt(runtime: FakeRuntime) -> WorkspacePluginRuntimeService:
    return cast(WorkspacePluginRuntimeService, runtime)


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin_setup, "_state", plugin_setup._ProcessState())


async def test_a_linux_setup_runs_under_the_workspace_lock_and_records_ready():
    service = FakeService()
    accessor = RecordingAccessor(ExecResult(0, "installed\n", "warning\n"))

    ready = await PluginSetupExecutor(_svc(service)).run(_job(), accessor)

    assert ready is True
    assert accessor.written == {f"{SETUP_DIR}/documents.sh": b"echo ready\n"}
    command, workdir, env, timeout = accessor.commands[0]
    assert command[:3] == ["sh", "-c", plugin_setup._LINUX_WRAPPER]
    assert command[4:] == [f"{SETUP_DIR}/.lock", f"{SETUP_DIR}/documents.sh"]
    assert (workdir, timeout) == ("/workspace", 120.0)
    assert env == {"OPENCURIA_SETTING_REGION": "eu", "OPENCURIA_PLUGIN": "documents"}
    assert service.finished == [(0, "installed\n\nwarning\n")]


async def test_a_windows_setup_runs_powershell_with_the_native_path():
    service = FakeService()
    accessor = RecordingAccessor(ExecResult(3, "", "broken"))
    accessor.guest = WINDOWS_GUEST

    ready = await PluginSetupExecutor(_svc(service)).run(
        _job(guest_os="windows"), accessor
    )

    assert ready is False
    command = accessor.commands[0][0]
    assert command[0] == "powershell.exe"
    assert command[-1] == WINDOWS_GUEST.to_native_path(f"{SETUP_DIR}/documents.ps1")
    assert service.finished == [(3, "broken")]


async def test_a_setup_another_worker_runs_is_not_started():
    service = FakeService(claims=False)
    accessor = RecordingAccessor(ExecResult(0))

    assert await PluginSetupExecutor(_svc(service)).run(_job(), accessor) is None
    assert accessor.commands == []
    assert service.finished == []


async def test_a_setup_that_cannot_run_is_recorded_as_failed():
    service = FakeService()

    ready = await PluginSetupExecutor(_svc(service)).run(
        _job(), RecordingAccessor(raises=True)
    )

    assert ready is False
    assert service.finished == [
        (None, "The setup could not run (RunnerAccessorError).")
    ]


async def test_an_interrupted_setup_is_recorded_and_the_cancel_propagates():
    service = FakeService()
    started = asyncio.Event()

    class Hanging(RecordingAccessor):
        async def _answer(self, call: tuple[Any, ...]) -> ExecResult:
            del call
            started.set()
            await asyncio.Event().wait()
            return ExecResult(0)

    task = asyncio.create_task(
        PluginSetupExecutor(_svc(service)).run(_job(), Hanging())
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert service.finished == [(None, "The setup was interrupted.")]


@dataclass
class FakeRuntime:
    """Answers the runtime service's setup questions."""

    jobs: dict[uuid.UUID, tuple[SetupJob | None, bool]] = field(
        default_factory=dict[uuid.UUID, tuple[SetupJob | None, bool]]
    )
    due: set[uuid.UUID] = field(default_factory=set[uuid.UUID])
    settled_after: int = 0
    asked: int = 0

    def setup_job(
        self, workspace_id: uuid.UUID, plugin_id: uuid.UUID
    ) -> tuple[SetupJob | None, bool]:
        del workspace_id
        return self.jobs.get(plugin_id, (None, False))

    def request_setups(self, workspace_id: uuid.UUID, org: uuid.UUID) -> set[uuid.UUID]:
        del workspace_id, org
        return set(self.due)

    def setups_settled(self, workspace_id: uuid.UUID, plugins: set[uuid.UUID]) -> bool:
        del workspace_id, plugins
        self.asked += 1
        return self.asked > self.settled_after


@dataclass
class Row:
    workspace_id: uuid.UUID
    plugin_id: uuid.UUID


async def test_the_worker_runs_due_setups_of_running_workspaces_only():
    stopped = uuid.uuid4()
    gone = uuid.uuid4()
    elsewhere = uuid.uuid4()
    runtime = FakeRuntime(
        jobs={
            PLUGIN: (_job(), True),
            stopped: (_job(plugin_id=stopped), False),
        }
    )
    service = FakeService(
        rows=[Row(WORKSPACE, PLUGIN), Row(elsewhere, stopped), Row(elsewhere, gone)]
    )
    runs: list[SetupJob] = []

    class Executor:
        async def run(self, job: SetupJob, accessor: object) -> bool:
            del accessor
            runs.append(job)
            return True

    async def opener(workspace_id: str) -> WorkspaceAccessor:
        assert workspace_id == str(WORKSPACE)
        return RecordingAccessor(ExecResult(0))

    worker = PluginSetupWorker(
        runtime=_rt(runtime),
        executor=cast(PluginSetupExecutor, Executor()),
        open_accessor=opener,
        service=_svc(service),
    )

    assert await worker.tick() == 1
    await asyncio.gather(*worker._running)
    assert [job.plugin_id for job in runs] == [PLUGIN]
    assert service.postponed == [(elsewhere, stopped)]


async def test_the_worker_skips_a_workspace_that_runs_a_setup_and_postpones_the_unreachable():
    runtime = FakeRuntime(jobs={PLUGIN: (_job(), True)})
    service = FakeService(rows=[Row(WORKSPACE, PLUGIN)])

    async def unreachable(workspace_id: str) -> WorkspaceAccessor:
        raise RunnerAccessorError(workspace_id)

    worker = PluginSetupWorker(
        runtime=_rt(runtime),
        open_accessor=unreachable,
        service=_svc(service),
    )
    lock = plugin_setup._state.lock(WORKSPACE)
    async with lock:
        assert await worker.tick() == 0
    assert await worker.tick() == 1
    await asyncio.gather(*worker._running)
    assert service.postponed == [(WORKSPACE, PLUGIN)]


async def test_the_worker_starts_once_and_stops_its_loop():
    worker = PluginSetupWorker(
        runtime=_rt(FakeRuntime()),
        service=_svc(FakeService()),
    )
    await worker.start()
    task = worker._task
    await worker.start()
    assert worker._task is task
    assert plugin_setup._state.worker_alive
    await asyncio.sleep(0)
    await worker.stop()
    assert worker._task is None
    assert not plugin_setup._state.worker_alive


@pytest.mark.parametrize("stopping", [False, True])
async def test_a_drained_worker_finishes_its_setups_and_a_stopped_one_does_not(
    stopping,
):
    """A replaced execution worker begins no setup, but leaves none half done."""
    runtime = FakeRuntime(jobs={PLUGIN: (_job(), True)})
    entered, finish = asyncio.Event(), asyncio.Event()
    ends: list[str] = []

    class Executor:
        async def run(self, job: SetupJob, accessor: object) -> bool:
            del job, accessor
            entered.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                ends.append("interrupted")
                raise
            ends.append("finished")
            return True

    async def opener(workspace_id: str) -> WorkspaceAccessor:
        del workspace_id
        return RecordingAccessor(ExecResult(0))

    worker = PluginSetupWorker(
        runtime=_rt(runtime),
        executor=cast(PluginSetupExecutor, Executor()),
        open_accessor=opener,
        service=_svc(FakeService(rows=[Row(WORKSPACE, PLUGIN)])),
    )
    await worker.start()
    await asyncio.wait_for(entered.wait(), 3)
    await worker.drain()
    assert worker.busy
    assert not plugin_setup._state.worker_alive
    if stopping:
        await worker.stop()
    else:
        finish.set()
        await poll_until(lambda: not worker.busy)
        await worker.start()
        assert plugin_setup._state.worker_alive
        await worker.stop()
    assert ends == ["interrupted" if stopping else "finished"]
    assert not worker.busy


async def test_chat_start_without_a_worker_queues_and_does_not_wait():
    runtime = FakeRuntime(due={PLUGIN})

    await settle_setups(_rt(runtime), WORKSPACE, uuid.uuid4(), wait_seconds=30)

    assert runtime.asked == 0


async def test_chat_start_waits_until_the_queued_setups_settle():
    runtime = FakeRuntime(due={PLUGIN}, settled_after=1)
    plugin_setup._state.worker_alive = True

    await settle_setups(_rt(runtime), WORKSPACE, uuid.uuid4(), wait_seconds=5)

    assert runtime.asked == 2
    assert plugin_setup._state.wake.is_set()


async def test_chat_start_gives_up_waiting_after_its_time():
    runtime = FakeRuntime(due={PLUGIN}, settled_after=1_000)
    plugin_setup._state.worker_alive = True

    await settle_setups(_rt(runtime), WORKSPACE, uuid.uuid4(), wait_seconds=0.6)

    assert runtime.asked >= 1
