"""Interrupted capture children must release reservations without losing images."""

import pytest

from apps.runners.models.workspaces import (
    Task,
)
from apps.runners.repositories.disposition import DispositionRepository
from apps.runners.services.capture import CaptureService
from apps.runners.services.disposition import DispositionService
from apps.runners.tests.support import has_busy_agent, interrupted_capture
from common.exceptions import ConflictError

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("phase", ["stop", "capture", "resume"])
def test_acknowledge_capture_closes_reservation_and_preserves_ready_image(
    service, runner, workspace, phase
):
    request, command, evidence = interrupted_capture(service, runner, workspace, phase)
    workspace.refresh_from_db()
    prior_state = (workspace.status, workspace.credentials_present)
    prior_pin = workspace.base_image_instance_id
    count = Task.objects.count()
    if phase == "stop":
        assert request.image.creating_task_id is None
    DispositionService._dispose(
        DispositionRepository.get(runner.organization_id, command.task_id),
        evidence,
        "acknowledge_interrupted",
    )
    CaptureService.tick()
    request.refresh_from_db()
    workspace.refresh_from_db()
    assert request.phase == "failed"
    assert request.resume_suppressed
    assert request.image.status == ("ready" if phase == "resume" else "failed")
    if phase == "resume":
        assert request.image.runner_ref == "/retained-capture.qcow2"
    assert (workspace.status, workspace.credentials_present) == prior_state
    assert workspace.base_image_instance_id == prior_pin
    assert workspace.current_task_id is None
    assert workspace.active_operation is None
    assert Task.objects.count() == count
    # The same version line can now reserve the next generation.
    CaptureService.allocate(
        workspace.id,
        captured_image_id=request.image.captured_image_id,
        has_busy_agent=has_busy_agent,
    )


@pytest.mark.parametrize("missing", ["quiescent", "execution_finished", "instance_id"])
def test_missing_disposition_proof_cannot_release_image_reservation(
    service, runner, workspace, missing
):
    request, command, evidence = interrupted_capture(service, runner, workspace, "stop")
    with pytest.raises(ConflictError, match="No fresh proof"):
        DispositionService._dispose(
            DispositionRepository.get(runner.organization_id, command.task_id),
            {**evidence, missing: False},
            "acknowledge_interrupted",
        )
    request.refresh_from_db()
    workspace.refresh_from_db()
    assert request.phase == "stop"
    assert request.image.status == "capturing"
    assert workspace.current_task_id == request.child_id


@pytest.mark.parametrize("status", ["ready", "pending_deletion", "deleting", "deleted"])
def test_stop_disposition_does_not_overwrite_finished_or_deleting_image(
    service, runner, workspace, status
):
    request, command, evidence = interrupted_capture(service, runner, workspace, "stop")
    image = request.image
    image.status = status
    image.runner_ref = "/preserved.qcow2"
    image.save()
    DispositionService._dispose(
        DispositionRepository.get(runner.organization_id, command.task_id),
        evidence,
        "acknowledge_interrupted",
    )
    image.refresh_from_db()
    assert image.status == status
    assert image.runner_ref == "/preserved.qcow2"
