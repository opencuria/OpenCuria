"""Test doubles of the scheduled task ports and unsaved model builders.

Every stub method fails the test when called; a test double subclasses a
stub and implements only the calls its scenario expects.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any, Self

from typing_extensions import override

from apps.harness.contracts.runs import NewSession, StartRunOptions
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from common.workspace_lifecycle import LaunchFacts
from common.workspace_sharing import WorkspaceAccess

#: Fields of a new daily task due at 09:00 UTC on 2025-01-04.
TASK_DEFAULTS: dict[str, object] = {
    "name": "Daily review",
    "owner_id": 1,
    "prompt": "Review",
    "mode": "build",
    "model": "",
    "reasoning_effort": "",
    "harness_id": "native",
    "skill_ids": [],
    "recurrence": "daily",
    "weekdays": [],
    "cron_expression": "",
    "run_date": None,
    "local_time": time(9),
    "timezone_name": "UTC",
    "enabled": True,
    "next_run_at": datetime(2025, 1, 4, 9, tzinfo=UTC),
}


def make_task(**fields: object) -> ScheduledTask:
    """Return an unsaved task with fresh ids and *fields* over the defaults."""
    values: dict[str, object] = {
        "id": uuid.uuid4(),
        "workspace_id": uuid.uuid4(),
        "organization_id": uuid.uuid4(),
        **TASK_DEFAULTS,
        **fields,
    }
    return ScheduledTask(**values)


def make_session(**fields: object) -> HarnessSession:
    """Return an unsaved chat with a fresh id."""
    return HarnessSession(id=uuid.uuid4(), **fields)


def make_message(**fields: object) -> HarnessMessage:
    """Return an unsaved assistant message with a fresh id."""
    return HarnessMessage(id=uuid.uuid4(), **fields)


@dataclass(frozen=True)
class Launch:
    """A workspace's lifecycle facts as a runner double reports them."""

    status: str | None
    active_operation: str | None = None
    runner_available: bool = True
    owner_is_active: bool = True
    current_task_id: uuid.UUID | None = None


def _unexpected(name: str) -> AssertionError:
    return AssertionError(f"unexpected call: {name}")


class StoreStub:
    """TaskStore that fails on every call."""

    def list_for_owner(
        self, *, organization_id: uuid.UUID, owner_id: int
    ) -> list[ScheduledTask]:
        raise _unexpected("list_for_owner")

    def get_for_owner(
        self,
        task_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        include_deleted: bool = False,
    ) -> ScheduledTask | None:
        raise _unexpected("get_for_owner")

    def create(self, **fields: object) -> ScheduledTask:
        raise _unexpected("create")

    def update(self, task: ScheduledTask, **fields: object) -> ScheduledTask:
        raise _unexpected("update")

    def update_waiting(self, task: ScheduledTask, **fields: object) -> bool:
        raise _unexpected("update_waiting")

    def delete(self, task: ScheduledTask) -> None:
        raise _unexpected("delete")

    def release_unstarted_claim(
        self, run_id: uuid.UUID, session_id: uuid.UUID, *, task_id: uuid.UUID
    ) -> bool:
        raise _unexpected("release_unstarted_claim")

    def list_runs(
        self, task: ScheduledTask, *, limit: int = 100
    ) -> list[ScheduledTaskRun]:
        raise _unexpected("list_runs")

    def run_number(self, run: ScheduledTaskRun) -> int:
        raise _unexpected("run_number")

    def was_sent(self, task_id: uuid.UUID) -> bool:
        return False

    def due(self, now: datetime) -> list[ScheduledTask]:
        raise _unexpected("due")

    def claim(
        self,
        task: ScheduledTask,
        *,
        scheduled_for: datetime,
        next_run_at: datetime | None,
        worker_id: uuid.UUID | None = None,
    ) -> ScheduledTaskRun | None:
        raise _unexpected("claim")

    def create_run(
        self,
        task: ScheduledTask,
        scheduled_for: datetime,
        *,
        worker_id: uuid.UUID | None = None,
    ) -> ScheduledTaskRun:
        raise _unexpected("create_run")

    def create_manual_run(
        self, task: ScheduledTask, scheduled_for: datetime
    ) -> ScheduledTaskRun:
        raise _unexpected("create_manual_run")

    def runs_for_occurrence(
        self, task_id: uuid.UUID, scheduled_for: datetime
    ) -> ScheduledTaskRun | None:
        raise _unexpected("runs_for_occurrence")

    def update_run(self, run: ScheduledTaskRun, **fields: object) -> ScheduledTaskRun:
        raise _unexpected("update_run")

    def active_runs(
        self,
        *,
        task_id: uuid.UUID | None = None,
        message_id: uuid.UUID | None = None,
    ) -> list[ScheduledTaskRun]:
        raise _unexpected("active_runs")

    def finish_run(
        self,
        run: ScheduledTaskRun,
        *,
        status: str,
        finished_at: datetime,
        error: str,
        reason: str = "",
    ) -> bool:
        raise _unexpected("finish_run")

    def pending_completion_checks(self) -> list[ScheduledTaskRun]:
        raise _unexpected("pending_completion_checks")

    def clear_completion_check(self, run_id: uuid.UUID) -> None:
        raise _unexpected("clear_completion_check")

    def lost_launches(self, *, manual_before: datetime) -> list[ScheduledTaskRun]:
        raise _unexpected("lost_launches")

    def give_back(self, run: ScheduledTaskRun) -> bool:
        raise _unexpected("give_back")

    def settle_lost(self, run: ScheduledTaskRun, **fields: object) -> bool:
        raise _unexpected("settle_lost")

    def mark_missed(
        self,
        task: ScheduledTask,
        *,
        scheduled_for: datetime,
        next_run_at: datetime | None,
    ) -> None:
        raise _unexpected("mark_missed")


class RunnerStub:
    """LaunchRunners whose domain services are this object; calls fail."""

    @property
    def workspace_lifecycle(self) -> RunnerStub:
        return self

    @property
    def workspace_access(self) -> RunnerStub:
        return self

    @property
    def heartbeat_reconciler(self) -> RunnerStub:
        return self

    def get_workspace_launch_state(self, workspace_id: uuid.UUID, /) -> LaunchFacts:
        raise _unexpected("get_workspace_launch_state")

    async def resume_workspace(self, workspace_id: uuid.UUID, /) -> object:
        raise _unexpected("resume_workspace")

    async def touch_workspace_activity(self, workspace_id: uuid.UUID, /) -> None:
        raise _unexpected("touch_workspace_activity")

    def has_active_access(
        self,
        user_id: int,
        workspace_id: uuid.UUID,
        /,
        *,
        organization_id: uuid.UUID,
        access: WorkspaceAccess,
    ) -> bool:
        raise _unexpected("has_active_access")

    async def auto_stop_if_inactive(self, workspace_id: uuid.UUID, /) -> object:
        raise _unexpected("auto_stop_if_inactive")


class EventsStub:
    """Conversation events that record the workspaces they announce."""

    def __init__(self) -> None:
        self.emitted: list[uuid.UUID] = []

    async def emit(self, workspace_id: uuid.UUID, /) -> None:
        self.emitted.append(workspace_id)


class HarnessStub:
    """LaunchHarness that fails on every run call; events are recorded."""

    def __init__(self) -> None:
        self.events = EventsStub()

    @property
    def conversation_events(self) -> EventsStub:
        return self.events

    def create_session(self, request: NewSession) -> HarnessSession:
        raise _unexpected("create_session")

    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions,
    ) -> HarnessMessage:
        raise _unexpected("start_run")

    def for_message(self, client_message_id: uuid.UUID, /) -> Self:
        return self

    def is_message_taken(self, session_id: uuid.UUID, /) -> bool:
        return False

    def is_running(self, session_id: uuid.UUID) -> bool:
        raise _unexpected("is_running")

    async def steer_run(
        self,
        session: Any,
        prompt: str,
        *,
        user_id: int | None = None,
        skill_ids: list[str] | None = None,
    ) -> Any:
        raise _unexpected("steer_run")


class StartingHarness(HarnessStub):
    """A harness that creates chats and starts runs without an agent."""

    @override
    def create_session(self, request: NewSession) -> HarnessSession:
        return make_session(
            workspace_id=request.workspace_id,
            organization_id=request.organization_id,
            title=request.title,
        )

    @override
    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions,
    ) -> HarnessMessage:
        return make_message(session=session, role="assistant")


class ChatsStub:
    """UnstartedChats that lets the creator decide (``release``)."""

    def discard_unstarted(
        self,
        session_id: uuid.UUID,
        *,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        release: Callable[[], bool],
    ) -> bool:
        return release()
