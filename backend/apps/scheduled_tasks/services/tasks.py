"""Scheduled-task orchestration. ORM access stays in repositories."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

import structlog
from django.utils import timezone

from apps.harness.execution.service import get_harness_service
from apps.harness.runs.settings import RunSettingsService
from apps.harness.services import HarnessService
from apps.harness.sessions.conversations import ConversationService
from apps.plugins.services.skills import PluginSkillService
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.recurrence import (
    next_occurrence,
    normalize_cron_expression,
    valid_timezone,
)
from apps.scheduled_tasks.repositories.tasks import ScheduledTaskRepository
from common.exceptions import NotFoundError

if TYPE_CHECKING:
    pass

log = structlog.get_logger(__name__)


class ScheduledTaskService:
    """Validate schedules, create task runs, and coordinate harness dispatch."""

    def __init__(
        self,
        repository: type[ScheduledTaskRepository] | None = None,
        harness: HarnessService | None = None,
        skills: PluginSkillService | None = None,
        conversations: ConversationService | None = None,
        run_settings: RunSettingsService | None = None,
    ) -> None:
        self.repository = repository or ScheduledTaskRepository
        self.harness = harness
        self.skills = skills or PluginSkillService()
        self.conversations = conversations or ConversationService()
        self.run_settings = run_settings or RunSettingsService(harness=self._harness)

    def _harness(self) -> HarnessService:
        return self.harness or get_harness_service()

    def list(self, *, organization_id: uuid.UUID, owner_id: int) -> list[ScheduledTask]:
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
        self,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        workspace_id: uuid.UUID,
        mode: str,
        harness_id: Any,
        model: Any,
        reasoning_effort: Any,
        skill_ids: Any,
    ) -> tuple[str, str, str, list[str]]:
        """Normalize the schedule's engine fields and check run readiness."""
        harness_id = self.run_settings.normalize_harness_id(harness_id)
        if not isinstance(model, str) or not isinstance(reasoning_effort, str):
            raise ValueError("model and reasoning_effort must be strings")
        skills = self._validate_skill_ids(skill_ids)
        if skills:
            # The same ownership and organization-visibility rules apply to
            # every engine; only the engine consuming the skill bodies differs.
            self.skills.resolve_bodies(
                skills, user_id=owner_id, organization_id=organization_id
            )
        model, effort = self.run_settings.validate_scheduled(
            organization_id=organization_id,
            owner_id=owner_id,
            workspace_id=workspace_id,
            mode=mode,
            harness_id=harness_id,
            model=model,
            reasoning_effort=reasoning_effort,
            skill_ids=skills,
        )
        return harness_id, model, effort, skills

    def create(
        self,
        *,
        organization_id: uuid.UUID,
        owner_id: int,
        workspace: Any,
        values: dict[str, Any],
    ) -> ScheduledTask:
        raw_prompt = values.get("prompt", "")
        raw_name = values.get("name", "")
        if not isinstance(raw_prompt, str) or not isinstance(raw_name, str):
            raise ValueError("name and prompt must be strings")
        prompt = raw_prompt.strip()
        name = raw_name.strip()
        if not prompt or not name:
            raise ValueError("name and prompt must not be empty")
        if len(name) > 255:
            raise ValueError("name must be at most 255 characters")
        if not isinstance(values.get("enabled", True), bool):
            raise ValueError("enabled must be a boolean")
        schedule = self._validate_schedule(values)
        raw_mode = values.get("mode", "build")
        if not isinstance(raw_mode, str):
            raise ValueError("mode must be plan or build")
        mode = raw_mode.strip().lower()
        if mode not in {"plan", "build"}:
            raise ValueError("mode must be plan or build")
        next_at = next_occurrence(after=timezone.now(), **schedule)
        harness_id, model, effort, skills = self._validate_engine_config(
            organization_id=organization_id,
            owner_id=owner_id,
            workspace_id=workspace.id,
            mode=mode,
            harness_id=values.get("harness_id", "native"),
            model=values.get("model", ""),
            reasoning_effort=values.get("reasoning_effort", ""),
            skill_ids=values.get("skill_ids"),
        )
        return self.repository.create(
            organization_id=organization_id,
            owner_id=owner_id,
            workspace=workspace,
            name=name,
            prompt=prompt,
            mode=mode,
            model=model,
            reasoning_effort=effort,
            harness_id=harness_id,
            skill_ids=skills,
            **schedule,
            enabled=bool(values.get("enabled", True)),
            next_run_at=next_at,
        )

    def update(
        self,
        task: ScheduledTask,
        values: dict[str, Any],
        *,
        workspace: Any | None = None,
    ) -> ScheduledTask:
        """Update a task; ``workspace`` is an already-authorized new target."""
        allowed = {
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
        changes = {key: value for key, value in values.items() if key in allowed}
        workspace_changed = workspace is not None and workspace.id != task.workspace_id
        if workspace_changed:
            changes["workspace"] = workspace
        target_workspace_id = workspace.id if workspace_changed else task.workspace_id
        defaults = {"harness_id": "native", "cron_expression": "", "run_date": None}
        combined = {key: getattr(task, key, defaults.get(key)) for key in allowed}
        combined.update(changes)
        if "name" in changes:
            if not isinstance(changes["name"], str):
                raise ValueError("name must be a string")
            changes["name"] = changes["name"].strip()
            if not changes["name"]:
                raise ValueError("name must not be empty")
            if len(changes["name"]) > 255:
                raise ValueError("name must be at most 255 characters")
        if "prompt" in changes:
            if not isinstance(changes["prompt"], str):
                raise ValueError("prompt must be a string")
            changes["prompt"] = changes["prompt"].strip()
            if not changes["prompt"]:
                raise ValueError("prompt must not be empty")
        schedule = self._validate_schedule(combined)
        changes.update(schedule)
        combined.update(schedule)
        if "mode" in changes and not isinstance(changes["mode"], str):
            raise ValueError("mode must be plan or build")
        if "mode" in changes:
            changes["mode"] = changes["mode"].strip().lower()
            combined["mode"] = changes["mode"]
        if "mode" in changes and changes["mode"] not in {"plan", "build"}:
            raise ValueError("mode must be plan or build")
        if "model" in changes:
            if not isinstance(changes["model"], str):
                raise ValueError("model must be a string")
            changes["model"] = changes["model"].strip()
            combined["model"] = changes["model"]
        if "reasoning_effort" in changes:
            if not isinstance(changes["reasoning_effort"], str):
                raise ValueError("reasoning_effort must be a string")
            changes["reasoning_effort"] = changes["reasoning_effort"].strip()
            combined["reasoning_effort"] = changes["reasoning_effort"]
        if "harness_id" in changes:
            changes["harness_id"] = self.run_settings.normalize_harness_id(
                changes["harness_id"]
            )
            combined["harness_id"] = changes["harness_id"]
            if changes["harness_id"] != getattr(task, "harness_id", "native"):
                # Model IDs and effort enums are engine-specific. Do not carry
                # one engine's explicit settings into the other by accident.
                if "model" not in changes:
                    combined["model"] = ""
                if "reasoning_effort" not in changes:
                    combined["reasoning_effort"] = ""
        if "skill_ids" in changes:
            changes["skill_ids"] = self._validate_skill_ids(changes["skill_ids"])
            combined["skill_ids"] = changes["skill_ids"]
            if combined["harness_id"] == "native" and changes["skill_ids"]:
                self.skills.resolve_bodies(
                    changes["skill_ids"],
                    user_id=task.owner_id,
                    organization_id=task.organization_id,
                )
        validate_engine = (
            workspace_changed
            or bool(
                {"mode", "model", "reasoning_effort", "harness_id"} & changes.keys()
            )
            or ("skill_ids" in changes and combined["harness_id"] != "native")
        )
        if validate_engine:
            harness_id, model, effort, skills = self._validate_engine_config(
                organization_id=task.organization_id,
                owner_id=task.owner_id,
                workspace_id=target_workspace_id,
                mode=combined.get("mode", task.mode),
                harness_id=combined.get(
                    "harness_id", getattr(task, "harness_id", "native")
                ),
                model=combined.get("model", task.model) or "",
                reasoning_effort=(
                    combined.get("reasoning_effort", task.reasoning_effort) or ""
                ),
                skill_ids=combined.get("skill_ids", task.skill_ids) or [],
            )
            changes.update(
                harness_id=harness_id,
                model=model,
                reasoning_effort=effort,
                skill_ids=skills,
            )
            combined.update(changes)
        if "enabled" in changes and not isinstance(changes["enabled"], bool):
            raise ValueError("enabled must be a boolean")
        cadence_changed = any(
            schedule[field] != getattr(task, field, defaults.get(field))
            for field in schedule
        )
        resumed = not task.enabled and combined.get("enabled", True)
        changes["next_run_at"] = (
            next_occurrence(after=timezone.now(), **schedule)
            if combined.get("enabled", True) and (cadence_changed or resumed)
            else task.next_run_at
        )
        return self.repository.update(task, **changes)

    def delete(self, task: ScheduledTask) -> None:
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
        return self.repository.finish_run(
            run,
            status=status,
            finished_at=message.completed_at,
            error=message.error or "",
        )

    def complete_assistant_run(self, message_id: uuid.UUID) -> None:
        """Settle linked task runs directly when their harness assistant finishes."""
        for run in self.repository.active_runs(message_id=message_id):
            self.finish_completed_run(run)

    @staticmethod
    def _validate_skill_ids(value: Any) -> list[str]:
        if value in (None, []):
            return []
        if not isinstance(value, list) or any(
            not isinstance(skill_id, str) or not skill_id.strip() for skill_id in value
        ):
            raise ValueError("skill_ids must be a list of non-empty UUID strings")
        normalized = list(dict.fromkeys(skill_id.strip() for skill_id in value))
        for skill_id in normalized:
            try:
                uuid.UUID(skill_id)
            except ValueError as exc:
                raise ValueError(f"Invalid skill_id: {skill_id}") from exc
        return normalized

    @staticmethod
    def _validate_schedule(values: dict[str, Any]) -> dict[str, Any]:
        """Normalize cadence fields, keyed like the model and ``next_occurrence``.

        Fields unused by the chosen recurrence are cleared.
        """
        from datetime import time as dt_time

        recurrence = values.get("recurrence", "daily")
        if (
            not isinstance(recurrence, str)
            or recurrence not in ScheduledTask.Recurrence.values
        ):
            raise ValueError("recurrence must be once, daily, weekly or cron")
        raw_weekdays = values.get("weekdays")
        if raw_weekdays is None:
            raw_weekdays = []
        if not isinstance(raw_weekdays, (list, tuple)):
            raise ValueError("weekdays must be a list of integers")
        if any(
            isinstance(day, bool) or not isinstance(day, int) for day in raw_weekdays
        ):
            raise ValueError("weekdays must contain integers from 0 (Mon) to 6 (Sun)")
        weekdays = list(raw_weekdays)
        cron = ""
        run_date = None
        if recurrence == "once":
            weekdays = []
            run_date = ScheduledTaskService._validate_run_date(values.get("run_date"))
        elif recurrence == "cron":
            # The cron expression carries the whole cadence, including days.
            weekdays = []
            cron = normalize_cron_expression(values.get("cron_expression"))
        elif recurrence == "daily":
            weekdays = []
        elif not weekdays or any(day not in range(7) for day in weekdays):
            raise ValueError(
                "weekly recurrence requires weekdays from 0 (Mon) to 6 (Sun)"
            )
        raw_time = values.get("local_time", "09:00")
        if isinstance(raw_time, str):
            if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", raw_time) is None:
                raise ValueError("local_time must be HH:MM")
            try:
                local_time = dt_time.fromisoformat(raw_time)
            except ValueError as exc:
                raise ValueError("local_time must be HH:MM") from exc
        else:
            local_time = raw_time
        if not isinstance(local_time, dt_time):
            raise ValueError("local_time must be HH:MM")
        if local_time.second or local_time.microsecond or local_time.tzinfo:
            raise ValueError("local_time must be HH:MM without seconds or timezone")
        zone = values.get("timezone_name", "UTC")
        if not isinstance(zone, str) or not zone.strip() or len(zone) > 64:
            raise ValueError("timezone_name must be a valid IANA timezone")
        zone = zone.strip()
        valid_timezone(zone)
        return {
            "recurrence": recurrence,
            "weekdays": sorted(set(weekdays)),
            "cron_expression": cron,
            "run_date": run_date,
            "local_time": local_time,
            "timezone_name": zone,
        }

    @staticmethod
    def _validate_run_date(value: Any) -> date:
        """Accept a calendar date or an ISO ``YYYY-MM-DD`` string."""
        if isinstance(value, date) and not isinstance(value, datetime):
            return value
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            try:
                return date.fromisoformat(value)
            except ValueError:
                pass
        raise ValueError("run_date must be a YYYY-MM-DD date for once recurrence")
