"""Request and response schemas of the scheduled tasks REST API."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from ninja import Schema

from apps.harness.schemas import ClientMessageId

#: Values of ``ScheduledTask.Recurrence``.
Recurrence = Literal["once", "daily", "weekly", "cron"]
#: Values of ``ScheduledTaskRun.Status``.
RunStatus = Literal[
    "claimed", "running", "succeeded", "error", "skipped", "interrupted"
]


class ScheduledTaskIn(Schema):
    """A new scheduled task in one of the caller's workspaces."""

    name: str
    workspace_id: uuid.UUID
    prompt: str
    mode: str = "build"
    model: str = ""
    reasoning_effort: str = ""
    harness_id: str = "native"
    skill_ids: list[str] = []
    recurrence: str = "daily"
    weekdays: list[int] = []
    cron_expression: str = ""
    run_date: date | None = None
    local_time: str = "09:00"
    timezone_name: str = "UTC"
    enabled: bool = True
    client_message_id: ClientMessageId = None


class ScheduledTaskPatchIn(Schema):
    """The fields of a scheduled task to change; absent fields stay."""

    name: str | None = None
    workspace_id: uuid.UUID | None = None
    prompt: str | None = None
    mode: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    harness_id: str | None = None
    skill_ids: list[str] | None = None
    recurrence: str | None = None
    weekdays: list[int] | None = None
    cron_expression: str | None = None
    run_date: date | None = None
    local_time: str | None = None
    timezone_name: str | None = None
    enabled: bool | None = None


class ScheduledTaskOut(Schema):
    """A scheduled task of the signed-in user."""

    id: uuid.UUID
    name: str
    workspace_id: uuid.UUID
    prompt: str
    mode: Literal["build", "plan"]
    model: str
    reasoning_effort: str
    harness_id: Literal["native", "claude", "codex"]
    skill_ids: list[str]
    recurrence: Recurrence
    weekdays: list[int]
    cron_expression: str
    run_date: date | None = None
    local_time: str
    timezone_name: str
    enabled: bool
    is_running: bool = False
    next_run_at: datetime
    created_at: datetime
    updated_at: datetime


class ScheduledTaskRunOut(Schema):
    """One run of a scheduled task, scheduled or started manually."""

    id: uuid.UUID
    scheduled_for: datetime
    trigger: Literal["scheduled", "manual"]
    #: The occurrence's configuration; free-form JSON in the contract.
    configuration_snapshot: dict[str, Any] = {}
    status: RunStatus
    session_id: uuid.UUID | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str = ""
    reason: str = ""
    assistant_finish: str = ""
    assistant_error: str = ""
