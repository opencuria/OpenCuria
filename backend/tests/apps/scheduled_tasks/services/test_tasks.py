import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

import pytest
from typing_extensions import override

from apps.harness.contracts.runs import (
    NewSession,
    StartRunOptions,
)
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.services.launcher import ScheduledRunLauncher
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation
from tests.apps.scheduled_tasks.launch_fixtures import (
    ChatsStub,
    HarnessStub,
    Launch,
    RunnerStub,
    StartingHarness,
    StoreStub,
    make_task,
)


def snapshot(task: ScheduledTask) -> dict[str, object]:
    """The configuration snapshot the repository writes when a run is claimed."""
    return {
        "name": task.name,
        "workspace_id": str(task.workspace_id),
        "organization_id": str(task.organization_id),
        "prompt": task.prompt,
        "mode": task.mode,
        "model": task.model,
        "reasoning_effort": task.reasoning_effort,
        "harness_id": task.harness_id,
        "skill_ids": list(task.skill_ids),
    }


def claimed_run(
    task: ScheduledTask, scheduled_for: datetime, **fields: object
) -> ScheduledTaskRun:
    """Return an unsaved claimed run of *task* with its snapshot."""
    values: dict[str, object] = {
        "status": ScheduledTaskRun.Status.CLAIMED,
        "configuration_snapshot": snapshot(task),
        **fields,
    }
    return ScheduledTaskRun(
        id=uuid.uuid4(), scheduled_task=task, scheduled_for=scheduled_for, **values
    )


class FakeRepository(StoreStub):
    #: Whether the task takes a claimed occurrence back.
    takes_back = False

    def __init__(self) -> None:
        self.rows: list[ScheduledTask] = []
        self.advanced: list[datetime | None] = []
        self.skipped: list[str] = []

    @override
    def run_number(self, run):
        return 1

    @override
    def due(self, now):
        return self.rows

    @override
    def active_runs(self, *, task_id=None, message_id=None):
        return []

    @override
    def claim(self, task, *, scheduled_for, next_run_at, worker_id=None):
        return claimed_run(task, scheduled_for)

    @override
    def mark_missed(self, task, *, scheduled_for, next_run_at):
        self.advanced.append(next_run_at)
        self.skipped.append("missed_occurrence")

    @override
    def update_run(self, run, **fields):
        for key, value in fields.items():
            setattr(run, key, value)
        if fields.get("status") == "skipped":
            self.skipped.append(run.reason)
        return run

    @override
    def update(self, task, **fields):
        for key, value in fields.items():
            setattr(task, key, value)
        return task

    @override
    def release_unstarted_claim(self, run_id, session_id, *, task_id):
        return True

    @override
    def give_back(self, run):
        return self.takes_back

    @override
    def create_run(self, task, scheduled_for, *, worker_id=None):
        return claimed_run(task, scheduled_for)

    @override
    def create_manual_run(self, task, scheduled_for):
        return claimed_run(task, scheduled_for)


def running(status: str = "running") -> Launch:
    """Return the launch state of an idle workspace with an online runner."""
    return Launch(status)


class FakeRunner(RunnerStub):
    """Runner service double for the workspace facts a launch reads."""

    def __init__(self, status: str = "running") -> None:
        self.status = status
        #: The launch state reads; tests replace it to script them.
        self.states: Callable[[], Launch] = lambda: running(self.status)

    @override
    def get_workspace_launch_state(self, workspace_id, /):
        return self.states()

    @override
    def has_active_access(self, user_id, workspace_id, /, *, organization_id, access):
        return True

    @override
    async def touch_workspace_activity(self, workspace_id, /):
        return None


class ResumingRunner(FakeRunner):
    @override
    async def resume_workspace(self, workspace_id, /):
        self.status = "running"


class UnexpectedHarness(HarnessStub):
    """A harness no run may reach."""

    def __init__(self, reason: str) -> None:
        super().__init__()
        self.reason = reason

    @override
    def create_session(self, request: NewSession) -> HarnessSession:
        pytest.fail(self.reason)


def make_service(
    repo: StoreStub,
    *,
    runner: RunnerStub | None = None,
    harness: HarnessStub | None = None,
) -> ScheduledRunLauncher:
    return ScheduledRunLauncher(
        repository=repo,
        runner=runner or FakeRunner(),
        harness=harness,
        conversations=ChatsStub(),
    )


@pytest.mark.asyncio
async def test_dispatch_skips_missed_occurrence_and_advances_without_catchup():
    repo = FakeRepository()
    due = datetime(2025, 1, 1, 9, tzinfo=UTC)
    repo.rows = [make_task(next_run_at=due)]
    service = ScheduledRunLauncher(repository=repo)
    await service.dispatch_due(now=datetime(2025, 1, 3, 12, tzinfo=UTC))
    assert repo.advanced == [datetime(2025, 1, 4, 9, tzinfo=UTC)]
    assert repo.skipped == ["missed_occurrence"]


@pytest.mark.asyncio
async def test_one_late_run_stands_for_the_occurrences_of_a_pause():
    due = datetime(2025, 1, 1, 9, tzinfo=UTC)
    claims: list[tuple[datetime, datetime | None]] = []

    class Claims(FakeRepository):
        @override
        def claim(self, task, *, scheduled_for, next_run_at, worker_id=None):
            claims.append((scheduled_for, next_run_at))
            return claimed_run(task, scheduled_for)

    repo = Claims()
    task = make_task(next_run_at=due, recurrence="cron", cron_expression="*/5 * * * *")
    repo.rows = [task]
    service = ScheduledRunLauncher(repository=repo)

    now = datetime(2025, 1, 1, 9, 12, 30, tzinfo=UTC)
    await service.dispatch_due(now=now, on_claim=lambda *_args: None)

    assert claims == [(due, datetime(2025, 1, 1, 9, 15, tzinfo=UTC))]


@pytest.mark.asyncio
async def test_stopped_workspace_resumes_then_starts_a_new_root_session():
    repo = FakeRepository()

    class RootChecking(StartingHarness):
        @override
        async def start_run(
            self,
            session: HarnessSession,
            prompt: str,
            options: StartRunOptions,
        ) -> HarnessMessage:
            assert session.parent_id is None
            return await super().start_run(session, prompt, options)

    task = make_task(prompt="Review changes")
    runner = ResumingRunner(status="stopped")
    service = make_service(repo, harness=RootChecking(), runner=runner)
    run = await service.run_now(task)
    assert run.status == ScheduledTaskRun.Status.RUNNING
    assert run.session is not None
    assert run.assistant_message is not None
    assert runner.status == "running"


@pytest.mark.asyncio
async def test_heartbeat_running_status_does_not_end_own_resume_wait(monkeypatch):
    """A heartbeat may report running before the runner confirms the resume."""
    repo = FakeRepository()
    state: dict[str, Launch] = {"value": running("stopped")}

    class HeartbeatRunner(FakeRunner):
        @override
        async def resume_workspace(self, workspace_id, /):
            # The resume operation is allocated, then a heartbeat sees the VM.
            state["value"] = Launch(
                "running",
                WorkspaceOperation.STARTING.value,
                current_task_id=uuid.uuid4(),
            )

    async def runner_confirms_resume(_):
        state["value"] = running()

    monkeypatch.setattr(asyncio, "sleep", runner_confirms_resume)
    task = make_task(next_run_at=datetime.now(UTC))
    runner = HeartbeatRunner()
    runner.states = lambda: state["value"]
    service = make_service(repo, harness=StartingHarness(), runner=runner)
    run = await service._launch(task, scheduled_for=task.next_run_at)
    assert run.status == ScheduledTaskRun.Status.RUNNING
    assert run.assistant_message is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state",
    [
        ("running", None, False),
        ("running", WorkspaceOperation.STOPPING.value, True),
    ],
)
async def test_running_workspace_is_skipped_when_runner_unavailable_or_busy(state):
    repo = FakeRepository()
    status, operation, available = state
    runner = FakeRunner()
    runner.states = lambda: Launch(status, operation, available)
    task = make_task(next_run_at=datetime.now(UTC))
    harness = UnexpectedHarness("an unsafe workspace cannot start a harness run")
    service = make_service(repo, runner=runner, harness=harness)
    run = await service._launch(task, scheduled_for=task.next_run_at)
    assert run.status == ScheduledTaskRun.Status.SKIPPED
    assert run.reason == "workspace_operation_active"


@pytest.mark.asyncio
async def test_resume_revalidates_state_before_start(monkeypatch):
    repo = FakeRepository()
    state_reads = iter(
        [
            Launch("stopped", WorkspaceOperation.STARTING.value),
            running(),
            Launch("running", WorkspaceOperation.STOPPING.value),
        ]
    )
    runner = FakeRunner()
    runner.states = lambda: next(state_reads)
    harness = UnexpectedHarness("state changed during resume; do not start a run")
    service = make_service(repo, runner=runner, harness=harness)

    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    task = make_task(next_run_at=datetime.now(UTC))
    run = await service._launch(task, scheduled_for=task.next_run_at)
    assert run.status == ScheduledTaskRun.Status.SKIPPED
    assert run.reason == "workspace_operation_active"


@pytest.mark.asyncio
async def test_resume_waits_when_status_is_resuming(monkeypatch):
    states = iter(
        [
            Launch("resuming", WorkspaceOperation.STARTING.value),
            running(),
        ]
    )
    runner = FakeRunner()
    runner.states = lambda: next(states)
    service = make_service(FakeRepository(), runner=runner)

    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    assert await service.admission._wait_for_workspace_running(
        uuid.uuid4(), timeout_seconds=1
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("due_again", [False, True])
async def test_cancelled_launch_is_interrupted_unless_it_is_due_again(due_again):
    repo = FakeRepository()
    repo.takes_back = due_again
    task = make_task()
    run = repo.create_run(task, datetime.now(UTC))
    started = asyncio.Event()

    class HangingLauncher(ScheduledRunLauncher):
        @override
        async def _launch(self, task, *, scheduled_for, ledger=None):
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    service = HangingLauncher(repository=repo)
    dispatch = asyncio.create_task(
        service.dispatch_claimed(task, run.scheduled_for, ledger=run)
    )
    await started.wait()
    dispatch.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dispatch
    assert (run.status, run.reason) == (
        ("claimed", "") if due_again else ("interrupted", "scheduler_stopped")
    )


@pytest.mark.asyncio
async def test_editing_task_does_not_move_imminent_occurrence():
    repo = FakeRepository()
    due = datetime.now(UTC) + timedelta(minutes=1)
    task = make_task(prompt="Old prompt", next_run_at=due)
    service = ScheduledTaskService(repository=repo)
    updated = service.update(task, {"prompt": "New prompt", "name": "Renamed"})
    assert updated.next_run_at == due


@pytest.mark.asyncio
async def test_second_manual_run_of_same_task_is_skipped():
    class OneActiveRun(FakeRepository):
        active = False

        @override
        def create_manual_run(self, task, scheduled_for):
            if self.active:
                return claimed_run(
                    task,
                    scheduled_for,
                    status=ScheduledTaskRun.Status.SKIPPED,
                    reason="task_already_active",
                )
            self.active = True
            return self.create_run(task, scheduled_for)

    task = make_task()
    service = make_service(OneActiveRun(), harness=StartingHarness())
    first = await service.run_now(task)
    second = await service.run_now(task)
    assert first.status == ScheduledTaskRun.Status.RUNNING
    assert second.status == ScheduledTaskRun.Status.SKIPPED
    assert second.reason == "task_already_active"


@pytest.mark.asyncio
async def test_manual_run_skips_busy_workspace_without_changing_schedule():
    repo = FakeRepository()
    scheduled = datetime(2025, 1, 4, 9, tzinfo=UTC)
    task = make_task(prompt="Review changes", next_run_at=scheduled)

    class BusyHarness(StartingHarness):
        @override
        async def start_run(
            self,
            session: HarnessSession,
            prompt: str,
            options: StartRunOptions,
        ) -> HarnessMessage:
            raise ConflictError("Another chat is already active in this workspace")

    service = make_service(repo, harness=BusyHarness())
    run = await service.run_now(task)
    assert run.status == ScheduledTaskRun.Status.SKIPPED
    assert run.reason == "other_chat_active"
    assert task.next_run_at == scheduled


def lifecycle_task() -> ScheduledTask:
    return make_task(next_run_at=datetime.now(UTC))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["running", "stopped"])
async def test_intervention_fence_skips_before_chat_creation_or_resume(status):
    class UnexpectedRunner(FakeRunner):
        @override
        async def resume_workspace(self, workspace_id, /):
            pytest.fail("intervention must block resume")

    runner = UnexpectedRunner()
    runner.states = lambda: Launch(status, current_task_id=uuid.uuid4())
    service = make_service(
        FakeRepository(),
        harness=UnexpectedHarness("intervention must block chat creation"),
        runner=runner,
    )
    run = await service.run_now(lifecycle_task())
    assert run.status == ScheduledTaskRun.Status.SKIPPED
    assert run.reason == "workspace_lifecycle_unresolved"
    assert "intervention required" in run.error


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [True, False])
@pytest.mark.parametrize("admission", ["create", "start"])
@pytest.mark.parametrize(
    ("operation", "current_task", "reason"),
    [
        (
            WorkspaceOperation.CAPTURING_IMAGE.value,
            uuid.uuid4(),
            "workspace_operation_active",
        ),
        (None, uuid.uuid4(), "workspace_lifecycle_unresolved"),
        (None, None, "other_chat_active"),
    ],
)
async def test_admission_conflict_uses_fresh_lifecycle_state(
    manual, admission, operation, current_task, reason
):
    repo = FakeRepository()
    runner = FakeRunner()
    task = lifecycle_task()

    def conflict() -> ConflictError:
        runner.states = lambda: Launch(
            "running", operation, current_task_id=current_task
        )
        # Deliberately unrelated wording: persisted state determines the reason.
        return ConflictError("Admission denied")

    class Harness(StartingHarness):
        @override
        def create_session(self, request: NewSession) -> HarnessSession:
            if admission == "create":
                raise conflict()
            return super().create_session(request)

        @override
        async def start_run(
            self,
            session: HarnessSession,
            prompt: str,
            options: StartRunOptions,
        ) -> HarnessMessage:
            raise conflict()

    harness = Harness()
    service = make_service(repo, runner=runner, harness=harness)
    if manual:
        run = await service.run_now(task)
    else:
        run = repo.create_run(task, task.next_run_at)
        await service.dispatch_claimed(task, task.next_run_at, ledger=run)
    assert run.status == ScheduledTaskRun.Status.SKIPPED
    assert run.reason == reason
    assert run.error == "Admission denied"
    assert len(harness.events.emitted) == (admission == "start")
    if admission == "start":
        assert run.session is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2025, 1, 1, 9, 0, 30, tzinfo=UTC), "claimed"),
        # The work was paused for an update meanwhile.
        (datetime(2025, 1, 1, 9, 30, tzinfo=UTC), "claimed"),
        (datetime(2025, 1, 1, 9, 31, tzinfo=UTC), "missed_occurrence"),
        (datetime(2025, 1, 3, 12, tzinfo=UTC), "missed_occurrence"),
    ],
)
async def test_one_time_task_claims_or_misses_its_only_occurrence(now, expected):
    due = datetime(2025, 1, 1, 9, tzinfo=UTC)
    task = make_task(next_run_at=due, recurrence="once", run_date=date(2025, 1, 1))
    outcomes: list[tuple[str, datetime | None]] = []

    class Outcomes(FakeRepository):
        @override
        def claim(self, task, *, scheduled_for, next_run_at, worker_id=None):
            outcomes.append(("claimed", next_run_at))
            return claimed_run(task, scheduled_for)

        @override
        def mark_missed(self, task, *, scheduled_for, next_run_at):
            outcomes.append(("missed_occurrence", next_run_at))

    repo = Outcomes()
    repo.rows = [task]
    service = ScheduledRunLauncher(repository=repo)
    await service.dispatch_due(now=now, on_claim=lambda *_args: None)
    # No following occurrence: the repository disables the finished task.
    assert outcomes == [(expected, None)]
