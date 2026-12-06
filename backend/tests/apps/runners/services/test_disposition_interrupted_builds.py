"""Interrupted builds must leave retryable metadata and keep current versions."""

import pytest

from apps.organizations.models import Membership
from apps.runners.models.workspaces import LifecycleCommand
from apps.runners.repositories.lifecycle import OperationRepository
from apps.runners.schemas.runners import OperationReleasedOut
from apps.runners.services.composition import RunnerService
from apps.runners.services.disposition import DispositionService, dispose
from apps.runners.services.operation_results import apply_result
from tests.apps.runners.support.workflows import (
    disposition_state,
    finish_build,
    request_build,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("has_current", [False, True])
@pytest.mark.parametrize("closed_directly", [False, True])
def test_interruption_and_explicit_close_reconcile_build_assignment(
    definition, runner, user, has_current, closed_directly
):
    current = None
    if has_current:
        job, current, task = request_build(definition, runner, user)
        assert finish_build(job, current, task)
    job, image, task = request_build(definition, runner, user)
    if not closed_directly:
        OperationRepository.intervene(task, "Build interrupted; intervention required")
        job.refresh_from_db()
        image.refresh_from_db()
        assert image.status == "failed"
        assert job.pending_generation_id is None
        assert job.status == ("active" if has_current else "failed")
    command = LifecycleCommand.objects.get(task=task)
    state = disposition_state(runner, task.id)
    result = dispose(
        state,
        {
            "identity": OperationRepository.envelope(command, {}),
            "status": "terminal",
            "instance_id": "current-runner-process",
            "execution_finished": True,
            "quiescent": True,
            "outcome_known": False,
        },
        "acknowledge_interrupted",
    )
    assert isinstance(result, OperationReleasedOut)
    assert result.released
    assert result.resources_preserved
    job.refresh_from_db()
    image.refresh_from_db()
    assert image.status == "failed"
    assert job.status == ("active" if has_current else "failed")
    assert job.pending_generation_id is None
    assert job.current_generation_id == (current.id if current else None)
    # A retry receives a new generation and independent lifecycle identity.
    job, retried, retry_task = request_build(definition, runner, user)
    assert retried.id != image.id
    assert retry_task.id != task.id
    assert finish_build(job, retried, retry_task)
    job.refresh_from_db()
    assert job.status == "active"
    assert job.current_generation_id == retried.id


@pytest.mark.parametrize("newer_build", [False, True])
@pytest.mark.parametrize("successful", [False, True])
def test_exact_late_result_resolves_intervention_without_overwriting_newer_build(
    definition, runner, user, newer_build, successful
):
    job, image, task = request_build(definition, runner, user)
    command = LifecycleCommand.objects.get(task=task)
    data = OperationRepository.envelope(command, command.payload)
    OperationRepository.intervene(task, "Deadline exceeded; intervention required")
    newer = request_build(definition, runner, user) if newer_build else None
    if newer is not None:
        job = newer[0]
    data.update(execution_finished=True, outcome_known=True)
    if successful:
        data["image_path"] = image.runner_ref
    else:
        data["error"] = "provisioning failed"
    service = RunnerService()
    assert apply_result(
        service,
        str(runner.id),
        "image:built" if successful else "image:build_failed",
        data,
    )
    job.refresh_from_db()
    image.refresh_from_db()
    assert image.status == ("ready" if successful else "failed")
    if newer is not None:
        _, newer_image, newer_task = newer
        assert job.pending_generation_id == newer_image.id
        assert job.build_task_id == newer_task.id
        assert job.current_generation_id is None
    else:
        assert job.pending_generation_id is None
        assert job.current_generation_id == (image.id if successful else None)
        assert job.status == ("active" if successful else "failed")


def test_wrong_runner_cannot_fail_build_or_close_interruption(
    definition, runner, offline_runner, user
):
    import uuid

    from common.exceptions import NotFoundError

    job, image, task = request_build(definition, runner, user)
    command = LifecycleCommand.objects.get(task=task)
    data = OperationRepository.envelope(command, command.payload)
    assert not apply_result(
        RunnerService(),
        str(offline_runner.id),
        "image:build_failed",
        {**data, "outcome_known": False},
    )
    job.refresh_from_db()
    image.refresh_from_db()
    assert job.status == "pending"
    assert image.status == "building"
    Membership.objects.create(user=user, organization=runner.organization, role="admin")
    with pytest.raises(NotFoundError):
        DispositionService.authorized(user, uuid.uuid4(), task.id, admin=True)
