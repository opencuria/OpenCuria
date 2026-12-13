"""Characterize lifecycle callback atomicity and acknowledgement decisions."""

from __future__ import annotations

import tomllib
import uuid
from pathlib import Path
from unittest.mock import Mock

import pytest

from apps.runners.enums import TaskType
from apps.runners.models.images import ImageBuildJob
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
    Workspace,
)
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.operation_results import RESULT_METHODS, apply_result
from apps.runners.services.runner_diagnostics import DIAGNOSTICS, FAILED
from tests.apps.runners.support.workflows import request_build

pytestmark = pytest.mark.django_db


@pytest.fixture
def pending_result(runner, workspace) -> tuple[Task, dict[str, object]]:
    """Allocate a bound stop result without delivering it to a runner."""
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    command = LifecycleCommand.objects.get(task=task)
    return task, OperationRepository.envelope(command, command.payload)


def test_callback_failure_rolls_back_state_journal_and_notifications(
    runner,
    workspace,
    pending_result,
    frontend,
    monkeypatch,
    django_capture_on_commit_callbacks,
) -> None:
    """A failed callback cannot commit partial state or publish its queued events."""
    task, data = pending_result
    service = RunnerService()
    callback = service.workspace_results.handle_workspace_stopped

    def fail_after_callback(
        task_id: str,
        workspace_id: str,
        runner_id: str,
        credentials_present: bool | None = None,
    ) -> None:
        callback(
            task_id,
            workspace_id,
            runner_id=runner_id,
            credentials_present=credentials_present,
        )
        assert Task.objects.get(pk=task_id).status == "completed"
        assert Workspace.objects.get(pk=workspace_id).status == "stopped"
        assert LifecycleCommand.objects.get(task_id=task_id).phase == "result"
        raise RuntimeError("callback interrupted")

    monkeypatch.setattr(
        service.workspace_results, "handle_workspace_stopped", fail_after_callback
    )
    with (
        django_capture_on_commit_callbacks(execute=True),
        pytest.raises(RuntimeError, match="callback interrupted"),
    ):
        apply_result(service, str(runner.id), "workspace:stopped", data)

    task.refresh_from_db()
    workspace.refresh_from_db()
    command = LifecycleCommand.objects.get(task=task)
    assert task.status == "pending"
    assert workspace.status == "running"
    assert workspace.current_task_id == task.id
    assert workspace.active_operation == "stopping"
    assert command.phase == "delivery"
    assert command.heartbeat_at is None
    frontend.assert_not_called()


def test_nonterminal_callback_filters_and_normalizes_payload(
    runner, workspace, pending_result
) -> None:
    """Only accepted callback fields are forwarded; unfinished work is not ACKed."""
    task, data = pending_result
    received = []

    def callback(task_id: str, runner_id: str, runner_ref: str) -> None:
        received.append((task_id, runner_id, runner_ref))

    service = Mock()
    service.workspace_results.handle_workspace_stopped = callback
    data = {**data, "image_ref": "/image.qcow2", "unused_field": True}
    assert not apply_result(service, str(runner.id), "workspace:stopped", data)
    assert received == [(str(task.id), str(runner.id), "/image.qcow2")]
    assert "runner_ref" not in data
    task.refresh_from_db()
    workspace.refresh_from_db()
    command = LifecycleCommand.objects.get(task=task)
    assert task.status == "pending"
    assert workspace.current_task_id == task.id
    assert command.phase == "result"
    assert command.heartbeat_at is not None


def test_failure_message_does_not_create_a_hidden_intervention_fence(
    runner, workspace, pending_result
) -> None:
    """A callback requiring intervention keeps its identity reserved for recovery."""
    task, data = pending_result

    def callback(task_id: str) -> None:
        TaskRepository.fail(
            Task.objects.get(pk=task_id),
            "Failure text mentioning intervention must not create a second state",
        )

    service = Mock()
    service.workspace_results.handle_workspace_stopped = callback
    assert apply_result(service, str(runner.id), "workspace:stopped", data)
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert task.status == "failed"
    assert workspace.current_task_id is None
    assert workspace.active_operation is None
    assert LifecycleCommand.objects.get(task=task).phase == "result"


@pytest.mark.parametrize(
    ("execution_finished", "outcome_known", "accepted"),
    [
        (True, True, True),
        (False, True, False),
        (True, False, False),
        (True, None, False),
    ],
)
def test_late_failure_needs_finished_known_execution(
    runner, workspace, pending_result, execution_finished, outcome_known, accepted
) -> None:
    """A backend timeout can be reconciled only with exact terminal runner proof."""
    task, data = pending_result
    OperationRepository.intervene(task, "Backend deadline; intervention required")
    service = RunnerService()
    assert (
        apply_result(
            service,
            str(runner.id),
            "workspace:error",
            {
                **data,
                "error": "stop failed",
                "observed_status": "running",
                "execution_finished": execution_finished,
                "outcome_known": outcome_known,
            },
        )
        is accepted
    )
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert task.status == "failed"
    assert workspace.current_task_id == (None if accepted else task.id)
    if accepted:
        # Runner text is never shown; an uncoded known failure gets the fallback.
        assert task.error == FAILED
        assert workspace.lifecycle_diagnostic == FAILED


@pytest.mark.parametrize(
    ("diagnostic_code", "reason"),
    [
        ("handler_failed", FAILED),
        ("build_script_failed", " ".join(DIAGNOSTICS["build_script_failed"])),
    ],
)
def test_failed_build_tells_its_coded_reason_in_the_build_log(
    definition, runner, user, diagnostic_code, reason
) -> None:
    """The build log the admin opens ends with the reason; runner text stays out."""
    job, _, task = request_build(definition, runner, user)
    command = LifecycleCommand.objects.get(task=task)
    runner_text = "Cannot access storage file '/var/lib/x.qcow2': Permission denied"
    assert apply_result(
        RunnerService(),
        str(runner.id),
        "image:build_failed",
        {
            **OperationRepository.envelope(command, command.payload),
            "error": runner_text,
            "diagnostic_code": diagnostic_code,
        },
    )
    job = ImageBuildJob.objects.get(pk=job.pk)
    assert job.status == "failed"
    assert job.build_log == f"Build failed: {reason}\n"
    assert Task.objects.get(pk=task.pk).error == reason


def test_vulture_ignores_no_handler_name_the_result_table_does_not_dispatch() -> None:
    """A handler dropped from RESULT_METHODS loses its vulture ignore with it."""
    pyproject = Path(__file__).resolve().parents[4] / "pyproject.toml"
    config = tomllib.loads(pyproject.read_text(encoding="utf-8"))["tool"]["vulture"]
    ignored = {name for name in config["ignore_names"] if name.startswith("handle_")}

    assert ignored
    assert ignored <= {route.method for route in RESULT_METHODS.values()}
