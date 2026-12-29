"""Opened terminals and desktops leave no rows for ever; commands keep theirs."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Task, Workspace
from apps.runners.repositories.lifecycle import (
    REQUESTS_KEPT_FOR,
    NewTask,
    TaskRepository,
)

pytestmark = pytest.mark.django_db


def asked(
    runner: Runner, workspace: Workspace, kind: TaskType, *, age: timedelta
) -> uuid.UUID:
    """Return a request of this *age* that nobody has answered."""
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(), runner=runner, workspace=workspace, task_type=kind
        )
    )
    Task.objects.filter(pk=task.pk).update(created_at=timezone.now() - age)
    return task.pk


def test_old_requests_are_forgotten_and_commands_kept(runner, workspace, monkeypatch):
    monkeypatch.setattr("apps.runners.repositories.lifecycle._FORGOTTEN_AT_ONCE", 2)
    old, young = REQUESTS_KEPT_FOR + timedelta(minutes=1), timedelta(minutes=1)
    gone = [
        asked(runner, workspace, kind, age=old)
        for kind in (
            TaskType.START_TERMINAL,
            TaskType.START_DESKTOP,
            TaskType.START_TERMINAL,
        )
    ]
    Task.objects.filter(pk=gone[0]).update(status=TaskStatus.COMPLETED)
    kept = {
        asked(runner, workspace, TaskType.START_TERMINAL, age=young),
        asked(runner, workspace, TaskType.STOP_WORKSPACE, age=old),
    }

    TaskRepository.forget_requests()
    assert Task.objects.filter(pk__in=gone).count() == 1

    TaskRepository.forget_requests()
    assert set(Task.objects.values_list("pk", flat=True)) == kept
