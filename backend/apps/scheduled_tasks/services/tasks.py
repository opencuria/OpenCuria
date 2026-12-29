"""Scheduled-task orchestration. ORM access stays in repositories."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time

import structlog
from django.utils import timezone
from typing_extensions import TypeIs

from apps.harness.contracts.commands import MESSAGE_ALREADY_SENT_CODE
from apps.harness.execution.service import get_harness_service
from apps.harness.runs.recovery import is_lost_turn
from apps.harness.runs.settings import NativeRunReadiness, RunSettingsService
from apps.harness.sessions.conversations import ConversationService
from apps.plugins.services.skills import PluginSkillService
from apps.scheduled_tasks.models import (
    RESTART_REASON,
    ScheduledTask,
    ScheduledTaskRun,
)
from apps.scheduled_tasks.recurrence import (
    Schedule,
    next_occurrence,
    normalize_cron_expression,
    valid_timezone,
)
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from apps.scheduled_tasks.services.ports import TaskStore
from common.exceptions import ConflictError, NotFoundError

log = structlog.get_logger(__name__)

#: Task input as the API and the MCP tools pass it (validated here).
TaskValues = Mapping[str, object]

#: Fields a task update may change.
_EDITABLE = frozenset(
    {
        "name",
        "prompt",
        "mode",
        "model",
        "reasoning_effort",
        "harness_id",
        "skill_ids",
        "recurrence",
        "weekdays",
        "cron_expression",
        "run_date",
        "local_time",
        "timezone_name",
        "enabled",
    }
)
_ENGINE_FIELDS = frozenset({"mode", "model", "reasoning_effort", "harness_id"})
_LOCAL_TIME = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")


class InvalidTaskError(ValueError):
    """A task field the caller gave is invalid (answered as a validation error)."""


def _already_sent() -> ConflictError:
    """Refuse a repeated creation whose message is not waiting any more."""
    return ConflictError(
        "This message was already sent", code=MESSAGE_ALREADY_SENT_CODE
    )


@dataclass(frozen=True)
class EngineRequest:
    """A schedule's engine selection, as given, for one owner and workspace."""

    organization_id: uuid.UUID
    owner_id: int
    workspace_id: uuid.UUID
    mode: str
    harness_id: object
    model: object
    reasoning_effort: object
    skill_ids: object


def _text(value: object, *, invalid: str) -> str:
    """Return *value* stripped; raise *invalid* unless it is a string."""
    if not isinstance(value, str):
        raise InvalidTaskError(invalid)
    return value.strip()


def _mode(value: object) -> str:
    """Return a valid run mode (``plan`` or ``build``)."""
    mode = _text(value, invalid="mode must be plan or build").lower()
    if mode not in {"plan", "build"}:
        raise InvalidTaskError("mode must be plan or build")
    return mode


def _name(value: object, *, invalid: str, empty: str) -> str:
    """Return a task name: a non-empty string of at most 255 characters."""
    name = _text(value, invalid=invalid)
    if not name:
        raise InvalidTaskError(empty)
    if len(name) > 255:
        raise InvalidTaskError("name must be at most 255 characters")
    return name


def _is_list(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Whether *value* is a JSON-like list (a tuple counts)."""
    return isinstance(value, (list, tuple))


def _weekdays(value: object) -> list[int]:
    """Return weekdays as given: a list of integers (unchecked range)."""
    if value is None:
        return []
    if not _is_list(value):
        raise InvalidTaskError("weekdays must be a list of integers")
    days: list[object] = list(value)
    weekdays = [
        day for day in days if isinstance(day, int) and not isinstance(day, bool)
    ]
    if len(weekdays) != len(days):
        raise InvalidTaskError("weekdays must contain integers from 0 (Mon) to 6 (Sun)")
    return weekdays


def _local_time(value: object) -> time:
    """Return a wall time given as ``HH:MM`` or a naive whole-minute time."""
    if isinstance(value, str):
        if _LOCAL_TIME.fullmatch(value) is None:
            raise InvalidTaskError("local_time must be HH:MM")
        try:
            value = time.fromisoformat(value)
        except ValueError as exc:
            raise InvalidTaskError("local_time must be HH:MM") from exc
    if not isinstance(value, time):
        raise InvalidTaskError("local_time must be HH:MM")
    if value.second or value.microsecond or value.tzinfo:
        raise InvalidTaskError("local_time must be HH:MM without seconds or timezone")
    return value


def _timezone_name(value: object) -> str:
    """Return a valid IANA time zone name."""
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise InvalidTaskError("timezone_name must be a valid IANA timezone")
    zone = value.strip()
    valid_timezone(zone)
    return zone


def _run_date(value: object) -> date:
    """Accept a calendar date or an ISO ``YYYY-MM-DD`` string."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise InvalidTaskError("run_date must be a YYYY-MM-DD date for once recurrence")


def _cadence(recurrence: str, values: TaskValues) -> tuple[list[int], str, date | None]:
    """Return the weekdays, cron expression and date *recurrence* uses."""
    weekdays = _weekdays(values.get("weekdays"))
    if recurrence == "once":
        return [], "", _run_date(values.get("run_date"))
    if recurrence == "cron":
        # The cron expression carries the whole cadence, including days.
        return [], normalize_cron_expression(values.get("cron_expression")), None
    if recurrence == "daily":
        return [], "", None
    if not weekdays or any(day not in range(7) for day in weekdays):
        raise InvalidTaskError(
            "weekly recurrence requires weekdays from 0 (Mon) to 6 (Sun)"
        )
    return weekdays, "", None


def validate_schedule(values: TaskValues) -> Schedule:
    """Normalize the cadence fields; fields the recurrence does not use clear."""
    recurrence = values.get("recurrence", "daily")
    if (
        not isinstance(recurrence, str)
        or recurrence not in ScheduledTask.Recurrence.values
    ):
        raise InvalidTaskError("recurrence must be once, daily, weekly or cron")
    weekdays, cron, run_date = _cadence(recurrence, values)
    return Schedule(
        recurrence=recurrence,
        local_time=_local_time(values.get("local_time", "09:00")),
        timezone_name=_timezone_name(values.get("timezone_name", "UTC")),
        weekdays=tuple(sorted(set(weekdays))),
        cron_expression=cron,
        run_date=run_date,
    )


def task_schedule(task: ScheduledTask) -> Schedule:
    """Return the schedule a task row stores."""
    return Schedule(
        recurrence=task.recurrence,
        local_time=task.local_time,
        timezone_name=task.timezone_name,
        weekdays=tuple(task.weekdays or ()),
        cron_expression=task.cron_expression,
        run_date=task.run_date,
    )


def _validate_skill_ids(value: object) -> list[str]:
    """Return distinct skill ids (UUID strings) in their given order."""
    if value is None or value == []:
        return []
    if not _is_list(value) or isinstance(value, tuple):
        raise InvalidTaskError("skill_ids must be a list of non-empty UUID strings")
    items: list[object] = list(value)
    given = [item.strip() for item in items if isinstance(item, str) and item.strip()]
    if len(given) != len(items):
        raise InvalidTaskError("skill_ids must be a list of non-empty UUID strings")
    normalized = list(dict.fromkeys(given))
    for skill_id in normalized:
        try:
            uuid.UUID(skill_id)
        except ValueError as exc:
            raise InvalidTaskError(f"Invalid skill_id: {skill_id}") from exc
    return normalized


class ScheduledTaskService:
    """Validate schedules, create task runs, and coordinate harness dispatch."""

    def __init__(
        self,
        repository: TaskStore | None = None,
        harness: NativeRunReadiness | None = None,
        skills: PluginSkillService | None = None,
        conversations: ConversationService | None = None,
        run_settings: RunSettingsService | None = None,
    ) -> None:
        self.repository: TaskStore = repository or ScheduledTaskRepository
        self.harness = harness
        self.skills = skills or PluginSkillService()
        self.conversations = conversations or ConversationService()
        self.run_settings = run_settings or RunSettingsService(harness=self._harness)

    def _harness(self) -> NativeRunReadiness:
        return self.harness or get_harness_service()

    def list(self, *, organization_id: uuid.UUID, owner_id: int) -> list[ScheduledTask]:
        """Return the owner's scheduled tasks in an organization."""
        return self.repository.list_for_owner(
            organization_id=organization_id, owner_id=owner_id
        )

    def get(
        self,
        task_id: uuid.UUID,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        include_deleted: bool = False,
    ) -> ScheduledTask:
        """Return one of the owner's tasks; raise NotFoundError otherwise."""
        task = self.repository.get_for_owner(
            task_id,
            organization_id=organization_id,
            owner_id=owner_id,
            include_deleted=include_deleted,
        )
        if task is None:
            raise NotFoundError("ScheduledTask", str(task_id))
        return task

    def _validate_engine_config(
        self, request: EngineRequest
    ) -> tuple[str, str, str, list[str]]:
        """Normalize the schedule's engine fields and check run readiness."""
        harness_id = self.run_settings.normalize_harness_id(request.harness_id)
        model, effort = request.model, request.reasoning_effort
        if not isinstance(model, str) or not isinstance(effort, str):
            raise InvalidTaskError("model and reasoning_effort must be strings")
        skills = _validate_skill_ids(request.skill_ids)
        if skills:
            # The same ownership and organization-visibility rules apply to
            # every engine; only the engine consuming the skill bodies differs.
            self.skills.resolve_bodies(
                skills,
                user_id=request.owner_id,
                organization_id=request.organization_id,
            )
        model, effort = self.run_settings.validate_scheduled(
            organization_id=request.organization_id,
            owner_id=request.owner_id,
            workspace_id=request.workspace_id,
            mode=request.mode,
            harness_id=harness_id,
            model=model,
            reasoning_effort=effort,
        )
        return harness_id, model, effort, skills

    def create(
        self,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        workspace_id: uuid.UUID,
        values: TaskValues,
        client_message_id: uuid.UUID | None = None,
    ) -> ScheduledTask:
        """Validate and save a new task for the owner's (authorized) workspace.

        A client that repeats its request gets the task it created before, with
        what it asks for now; ``message_already_sent`` when that one ran or was
        deleted since, or when the message started a chat right away.
        """
        task_id = (
            uuid.uuid5(workspace_id, f"{owner_id}:{client_message_id}")
            if client_message_id
            else None
        )
        if task_id is not None:
            earlier = self.repository.get_for_owner(
                task_id,
                organization_id=organization_id,
                owner_id=owner_id,
                include_deleted=True,
            )
            if earlier is not None:
                return self._repeated(earlier, values)
            if self.repository.was_sent(task_id):
                raise _already_sent()
        raw_prompt = values.get("prompt", "")
        raw_name = values.get("name", "")
        if not isinstance(raw_prompt, str) or not isinstance(raw_name, str):
            raise InvalidTaskError("name and prompt must be strings")
        prompt = raw_prompt.strip()
        if not prompt or not raw_name.strip():
            raise InvalidTaskError("name and prompt must not be empty")
        name = _name(raw_name, invalid="", empty="")
        enabled = values.get("enabled", True)
        if not isinstance(enabled, bool):
            raise InvalidTaskError("enabled must be a boolean")
        schedule = validate_schedule(values)
        mode = _mode(values.get("mode", "build"))
        next_at = next_occurrence(schedule, after=timezone.now())
        harness_id, model, effort, skills = self._validate_engine_config(
            EngineRequest(
                organization_id=organization_id,
                owner_id=owner_id,
                workspace_id=workspace_id,
                mode=mode,
                harness_id=values.get("harness_id", "native"),
                model=values.get("model", ""),
                reasoning_effort=values.get("reasoning_effort", ""),
                skill_ids=values.get("skill_ids"),
            )
        )
        return self.repository.create(
            id=task_id,
            organization_id=organization_id,
            owner_id=owner_id,
            workspace_id=workspace_id,
            name=name,
            prompt=prompt,
            mode=mode,
            model=model,
            reasoning_effort=effort,
            harness_id=harness_id,
            skill_ids=skills,
            **schedule.fields(),
            enabled=enabled,
            next_run_at=next_at,
        )

    def _repeated(self, task: ScheduledTask, values: TaskValues) -> ScheduledTask:
        """Answer a repeated creation with its task, as it is asked for now."""
        if task.is_deleted or task.enabled != values.get("enabled", True):
            raise _already_sent()
        # Its time may come right now: then it is sent as it was.
        if not self.repository.update_waiting(task, **self._changes(task, values)):
            raise _already_sent()
        return task

    def update(
        self,
        task: ScheduledTask,
        values: TaskValues,
        *,
        workspace_id: uuid.UUID | None = None,
    ) -> ScheduledTask:
        """Update a task; ``workspace_id`` is an already-authorized new target."""
        return self.repository.update(task, **self._changes(task, values, workspace_id))

    def _changes(
        self,
        task: ScheduledTask,
        values: TaskValues,
        workspace_id: uuid.UUID | None = None,
    ) -> dict[str, object]:
        """Return the validated model fields an update of *task* saves."""
        changes: dict[str, object] = {
            key: value for key, value in values.items() if key in _EDITABLE
        }
        target = workspace_id if workspace_id != task.workspace_id else None
        if target is not None:
            changes["workspace_id"] = target
        combined: dict[str, object] = {
            key: getattr(task, key) for key in _EDITABLE
        } | changes
        _normalize_texts(changes)
        schedule = validate_schedule(combined)
        changes.update(schedule.fields())
        combined.update(schedule.fields())
        self._normalize_engine_changes(task, changes, combined)
        if target is not None or self._engine_changed(changes, combined):
            engine = self._validate_engine_config(
                _engine_request(task, combined, target or task.workspace_id)
            )
            changes.update(zip(_ENGINE_RESULT, engine, strict=True))
            combined.update(changes)
        if "enabled" in changes and not isinstance(changes["enabled"], bool):
            raise InvalidTaskError("enabled must be a boolean")
        enabled = combined.get("enabled", True)
        cadence_changed = schedule != task_schedule(task)
        resumed = not task.enabled and enabled
        changes["next_run_at"] = (
            next_occurrence(schedule, after=timezone.now())
            if enabled and (cadence_changed or resumed)
            else task.next_run_at
        )
        return changes

    def _normalize_engine_changes(
        self,
        task: ScheduledTask,
        changes: dict[str, object],
        combined: dict[str, object],
    ) -> None:
        """Validate changed engine fields; a new engine drops the old settings."""
        if "mode" in changes:
            changes["mode"] = combined["mode"] = _mode(changes["mode"])
        for key in ("model", "reasoning_effort"):
            if key in changes:
                changes[key] = combined[key] = _text(
                    changes[key], invalid=f"{key} must be a string"
                )
        if "harness_id" in changes:
            harness_id = self.run_settings.normalize_harness_id(changes["harness_id"])
            changes["harness_id"] = combined["harness_id"] = harness_id
            if harness_id != task.harness_id:
                # Model IDs and effort enums are engine-specific. Do not carry
                # one engine's explicit settings into the other by accident.
                for key in ("model", "reasoning_effort"):
                    if key not in changes:
                        combined[key] = ""
        if "skill_ids" in changes:
            skills = _validate_skill_ids(changes["skill_ids"])
            changes["skill_ids"] = combined["skill_ids"] = skills
            if combined["harness_id"] == "native" and skills:
                self.skills.resolve_bodies(
                    skills, user_id=task.owner_id, organization_id=task.organization_id
                )

    @staticmethod
    def _engine_changed(
        changes: dict[str, object], combined: dict[str, object]
    ) -> bool:
        """Whether the update touches what the engine must accept again."""
        return bool(_ENGINE_FIELDS & changes.keys()) or (
            "skill_ids" in changes and combined["harness_id"] != "native"
        )

    def delete(self, task: ScheduledTask) -> None:
        """Delete a task (soft: its run history stays)."""
        self.repository.delete(task)

    def list_runs(self, task: ScheduledTask) -> list[ScheduledTaskRun]:
        """Repair completed history for this owned task before returning it."""
        for run in self.repository.active_runs(task_id=task.id):
            self.finish_completed_run(run)
        return self.repository.list_runs(task)

    def finish_completed_run(self, run: ScheduledTaskRun) -> bool:
        """Project the exact assistant outcome without overwriting terminal runs."""
        message = run.assistant_message
        if message is None or message.completed_at is None:
            return False
        status = (
            ScheduledTaskRun.Status.ERROR
            if message.error or message.finish == "error"
            else ScheduledTaskRun.Status.SUCCEEDED
        )
        lost = is_lost_turn(message)
        return self.repository.finish_run(
            run,
            status=ScheduledTaskRun.Status.INTERRUPTED if lost else status,
            finished_at=message.completed_at,
            error=message.error or "",
            reason=RESTART_REASON if lost else "",
        )

    def complete_assistant_run(self, message_id: uuid.UUID) -> None:
        """Settle linked task runs directly when their harness assistant finishes."""
        for run in self.repository.active_runs(message_id=message_id):
            self.finish_completed_run(run)


#: The engine fields ``_validate_engine_config`` returns, in order.
_ENGINE_RESULT = ("harness_id", "model", "reasoning_effort", "skill_ids")


def _normalize_texts(changes: dict[str, object]) -> None:
    """Validate and strip a changed name and prompt in place."""
    if "name" in changes:
        changes["name"] = _name(
            changes["name"],
            invalid="name must be a string",
            empty="name must not be empty",
        )
    if "prompt" in changes:
        prompt = _text(changes["prompt"], invalid="prompt must be a string")
        if not prompt:
            raise InvalidTaskError("prompt must not be empty")
        changes["prompt"] = prompt


def _engine_request(
    task: ScheduledTask, combined: dict[str, object], workspace_id: uuid.UUID
) -> EngineRequest:
    """Return the engine selection an update leaves, for its target workspace."""
    mode = combined.get("mode", task.mode)
    return EngineRequest(
        organization_id=task.organization_id,
        owner_id=task.owner_id,
        workspace_id=workspace_id,
        mode=mode if isinstance(mode, str) else task.mode,
        harness_id=combined.get("harness_id", task.harness_id),
        model=combined.get("model", task.model) or "",
        reasoning_effort=combined.get("reasoning_effort", task.reasoning_effort) or "",
        skill_ids=combined.get("skill_ids", task.skill_ids) or [],
    )
