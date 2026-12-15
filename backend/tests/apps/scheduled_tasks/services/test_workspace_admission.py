"""Scheduled work gets a cleanly running workspace of its owner, or a reason."""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from structlog.testing import capture_logs
from typing_extensions import override

from apps.scheduled_tasks.services.workspace_admission import (
    WorkspaceAdmission,
    WorkspaceSkip,
)
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceOperation
from common.workspace_sharing import WorkspaceAccess
from tests.apps.scheduled_tasks.launch_fixtures import Launch, RunnerStub

pytestmark = pytest.mark.asyncio

WORKSPACE = uuid.uuid4()
ORGANIZATION = uuid.uuid4()
OWNER = 3
STARTING = WorkspaceOperation.STARTING.value
STOPPING = WorkspaceOperation.STOPPING.value
UNAVAILABLE = WorkspaceSkip("workspace_unavailable", "Workspace is no longer available")
UNRESOLVED = WorkspaceSkip(
    "workspace_lifecycle_unresolved",
    "Workspace lifecycle outcome unresolved; intervention required",
)
BUSY = WorkspaceSkip(
    "workspace_operation_active",
    "Workspace runner is offline or a lifecycle operation is active",
)
UNCLEAN = WorkspaceSkip(
    "workspace_operation_active",
    "Workspace is not running cleanly or a lifecycle operation is active",
)
RESUME_REFUSED = WorkspaceSkip(
    "workspace_resume_failed", "Workspace operation is active or its runner is offline"
)
RESUME_BLOCKED = WorkspaceSkip(
    "workspace_resume_failed",
    "Workspace runner is offline or another operation is active",
)
RESUME_TIMEOUT = WorkspaceSkip(
    "workspace_resume_failed", "Workspace did not finish resuming before timeout"
)


@pytest.fixture(autouse=True)
def no_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    """A resume wait that would poll again fails at once instead of sleeping."""

    async def unexpected(seconds: float) -> None:
        raise AssertionError(f"unexpected {seconds} s poll")

    monkeypatch.setattr("asyncio.sleep", unexpected)


class Runner(RunnerStub):
    """Reports scripted launch states and ownership in order (the last repeats)."""

    def __init__(self, *states: Launch, owned: tuple[bool, ...] = (True,)) -> None:
        self.states = list(states)
        self.owned = list(owned)
        self.reads: list[uuid.UUID] = []
        self.owner_checks: list[tuple[int, uuid.UUID, uuid.UUID, WorkspaceAccess]] = []
        self.resumed: list[uuid.UUID] = []
        self.on_resume: Callable[[], None] = lambda: None

    @override
    def get_workspace_launch_state(self, workspace_id, /):
        self.reads.append(workspace_id)
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    @override
    def has_active_access(self, user_id, workspace_id, /, *, organization_id, access):
        self.owner_checks.append((user_id, workspace_id, organization_id, access))
        return self.owned.pop(0) if len(self.owned) > 1 else self.owned[0]

    @override
    async def resume_workspace(self, workspace_id, /):
        self.resumed.append(workspace_id)
        self.on_resume()


async def prepare(runner: Runner) -> WorkspaceSkip | None:
    return await WorkspaceAdmission(runner).prepare_workspace(
        workspace_id=WORKSPACE, owner_id=OWNER, organization_id=ORGANIZATION
    )


async def test_a_clean_running_workspace_of_its_owner_is_ready() -> None:
    runner = Runner(Launch("running"))

    assert await prepare(runner) is None
    assert (
        runner.owner_checks
        == [(OWNER, WORKSPACE, ORGANIZATION, WorkspaceAccess.USE)] * 2
    )
    assert set(runner.reads) == {WORKSPACE}
    assert runner.resumed == []


@pytest.mark.parametrize(
    ("launch", "owned", "skip"),
    [
        (Launch(None), True, UNAVAILABLE),
        (Launch("running"), False, UNAVAILABLE),
        (Launch("stopped", owner_is_active=False), True, UNAVAILABLE),
        (Launch("running", current_task_id=uuid.uuid4()), True, UNRESOLVED),
        (Launch("running", runner_status="offline"), True, BUSY),
        (Launch("running", STOPPING), True, BUSY),
        (Launch("stopped", STOPPING), True, RESUME_REFUSED),
        (Launch("stopped", runner_status="offline"), True, RESUME_REFUSED),
        (Launch("resuming", STOPPING), True, RESUME_BLOCKED),
        (Launch("resuming", runner_status="offline"), True, RESUME_BLOCKED),
        (
            Launch("error"),
            True,
            WorkspaceSkip("workspace_not_running", "Workspace is error"),
        ),
    ],
)
async def test_unusable_workspaces_are_refused_without_a_resume(
    launch: Launch, owned: bool, skip: WorkspaceSkip
) -> None:
    runner = Runner(launch, owned=(owned,))

    assert await prepare(runner) == skip
    assert runner.resumed == []


async def test_a_stopped_workspace_is_resumed_and_revalidated() -> None:
    runner = Runner(Launch("stopped"))

    def resumed() -> None:
        runner.states = [Launch("running")]

    runner.on_resume = resumed

    assert await prepare(runner) is None
    assert runner.resumed == [WORKSPACE]
    assert len(runner.owner_checks) == 2


@pytest.mark.parametrize(
    "launch",
    [Launch("stopped", STARTING), Launch("resuming"), Launch("resuming", STARTING)],
)
async def test_a_resume_in_flight_is_awaited_not_repeated(launch: Launch) -> None:
    runner = Runner(launch, Launch("running"))

    assert await prepare(runner) is None
    assert runner.resumed == []


async def test_a_heartbeat_running_status_does_not_end_the_resume_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Running with the resume operation still active is not the confirmation."""
    runner = Runner(Launch("stopped"), Launch("running", STARTING))
    pauses: list[float] = []

    async def confirm(seconds: float) -> None:
        pauses.append(seconds)
        runner.states = [Launch("running")]

    monkeypatch.setattr("asyncio.sleep", confirm)

    assert await prepare(runner) is None
    assert pauses == [1]


async def test_a_resume_that_ends_elsewhere_times_out_as_a_resume_failure() -> None:
    runner = Runner(Launch("stopped"), Launch("error"))

    assert await prepare(runner) == RESUME_TIMEOUT
    assert runner.resumed == [WORKSPACE]


async def test_a_failing_resume_reports_its_error_and_logs_the_details() -> None:
    runner = Runner(Launch("stopped"))

    def fail() -> None:
        raise RuntimeError("runner unreachable")

    runner.on_resume = fail

    with capture_logs() as logs:
        skip = await prepare(runner)

    assert skip == WorkspaceSkip("workspace_resume_failed", "runner unreachable")
    assert [(log["event"], log["log_level"], log["exc_info"]) for log in logs] == [
        ("scheduled_workspace_resume_failed", "warning", True)
    ]
    assert logs[0]["workspace_id"] == str(WORKSPACE)


async def test_a_resume_refused_by_admission_raises_for_classification() -> None:
    runner = Runner(Launch("stopped"))

    def refuse() -> None:
        raise ConflictError("Workspace is busy")

    runner.on_resume = refuse

    with pytest.raises(ConflictError, match="Workspace is busy"):
        await prepare(runner)


@pytest.mark.parametrize(
    ("after", "owned", "skip"),
    [
        (Launch("running", STOPPING), True, UNCLEAN),
        (Launch("running", runner_status="offline"), True, UNCLEAN),
        (Launch("stopped"), True, UNCLEAN),
        (Launch("running"), False, UNAVAILABLE),
        (Launch("running", current_task_id=uuid.uuid4()), True, UNRESOLVED),
    ],
)
async def test_the_state_after_bringing_it_up_is_checked_again(
    after: Launch, owned: bool, skip: WorkspaceSkip
) -> None:
    runner = Runner(Launch("running"), after, owned=(True, owned))

    assert await prepare(runner) == skip


@pytest.mark.parametrize(
    ("launch", "reason"),
    [
        (Launch(None), "workspace_unavailable"),
        (Launch("running", owner_is_active=False), "workspace_unavailable"),
        (
            Launch("running", current_task_id=uuid.uuid4()),
            "workspace_lifecycle_unresolved",
        ),
        (
            Launch("running", STOPPING, current_task_id=uuid.uuid4()),
            "workspace_operation_active",
        ),
        (Launch("running", runner_status="offline"), "workspace_operation_active"),
        (Launch("stopped"), "workspace_not_running"),
        (Launch(""), "workspace_unavailable"),
        (Launch("running"), "other_chat_active"),
    ],
)
async def test_conflicts_are_classified_from_the_persisted_state(
    launch: Launch, reason: str
) -> None:
    runner = Runner(launch)

    skip = await WorkspaceAdmission(runner).classify_workspace_conflict(
        WORKSPACE, ConflictError("Admission denied")
    )

    assert skip == WorkspaceSkip(reason, "Admission denied")
    assert runner.reads == [WORKSPACE]
