"""Request and response schemas of the scheduled tasks REST API."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from ninja import Schema


class ScheduledTaskIn(Schema):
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


class ScheduledTaskPatchIn(Schema):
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
    id: uuid.UUID
    name: str
    workspace_id: uuid.UUID
    prompt: str
    mode: str
    model: str
    reasoning_effort: str
    harness_id: str
    skill_ids: list[str]
    recurrence: str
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
    id: uuid.UUID
    scheduled_for: datetime
    trigger: str
    configuration_snapshot: dict = {}
    status: str
    session_id: uuid.UUID | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str = ""
    reason: str = ""
    assistant_finish: str = ""
    assistant_error: str = ""
