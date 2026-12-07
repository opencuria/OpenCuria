"""Reset and update recreate a workspace on its own or the latest image version."""

import pytest

from apps.harness.models.sessions import HarnessSession
from apps.runners.models.workspaces import (
    LifecycleCommand,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.image_lines import ImageLineRepository
from apps.runners.services.recreate import RecreateService
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    make_line,
    qemu_workspace,
)
from tests.apps.runners.support.workflows import drive, has_busy_agent

pytestmark = pytest.mark.django_db


def test_reset_keeps_identity_and_reprovisions_same_version(service, runner, user):
    _, (v1,) = make_line(runner, user)
    ws = qemu_workspace(runner, user, v1)
    session = HarnessSession.objects.create(
        workspace=ws, organization_id=runner.organization_id, status="idle"
    )
    _, remove, request = RecreateService.allocate(
        ws.id, v1.id, has_busy_agent=has_busy_agent
    )
    assert request.reason == "reset"
    assert remove.type == "remove_workspace"
    ws.refresh_from_db()
    assert ws.active_operation == "resetting"
    with pytest.raises(ConflictError):
        WorkspaceAdmissionService().ensure_interactions_available(ws.id)
    assert drive(service, runner, request, "workspace:removed", result="deleted") == []
    ws.refresh_from_db()
    request.refresh_from_db()
    assert ws.status == "creating"
    assert ws.active_operation == "resetting"
    command = LifecycleCommand.objects.get(task=request.child)
    assert command.event == "task:create_workspace_from_image_instance"
    assert command.payload["workspace_id"] == str(ws.id)
    assert command.payload["image_ref"] == v1.runner_ref
    done = drive(
        service,
        runner,
        request,
        "workspace:created",
        status="running",
        credentials_present=False,
    )
    assert done == [
        {
            "workspace_id": str(ws.id),
            "phase": "completed",
            "status": "running",
            "diagnostic": "",
        }
    ]
    ws.refresh_from_db()
    assert ws.status == "running"
    assert ws.active_operation is None
    assert ws.base_image_instance_id == v1.id
    assert ws.pending_base_image_instance_id is None
    assert HarnessSession.objects.filter(pk=session.pk, workspace=ws).exists()


def test_update_moves_to_latest_and_releases_old_pin(service, runner, user):
    _, (v1, v2) = make_line(runner, user, ("ready", "ready"))
    ws = qemu_workspace(runner, user, v1)
    _, _, request = RecreateService.allocate(
        ws.id, v2.id, has_busy_agent=has_busy_agent
    )
    assert request.reason == "update"
    assert ImageLineRepository.pin_counts([v1.id, v2.id]) == {v1.id: 1, v2.id: 1}
    drive(service, runner, request, "workspace:removed", result="deleted")
    ws.refresh_from_db()
    assert ws.base_image_instance_id == v2.id
    assert ImageLineRepository.pin_counts([v1.id]) == {}


def test_update_rejects_stale_and_foreign_targets(runner, user):
    _, (v1, v2, v3) = make_line(runner, user, ("ready", "ready", "ready"))
    _, (other,) = make_line(runner, user, name="Other")
    ws = qemu_workspace(runner, user, v1)
    with pytest.raises(ConflictError, match="newer"):
        RecreateService.allocate(ws.id, v2.id, has_busy_agent=has_busy_agent)
    with pytest.raises(ConflictError, match="latest version of its image"):
        RecreateService.allocate(ws.id, other.id, has_busy_agent=has_busy_agent)
    assert not WorkspaceRecreateRequest.objects.exists()
    _, _, request = RecreateService.allocate(
        ws.id, v3.id, has_busy_agent=has_busy_agent
    )
    assert request.reason == "update"


@pytest.mark.parametrize(
    "state", ["deleted_version", "busy_operation", "creating", "agent_busy"]
)
def test_recreate_rejects_undefined_states(runner, user, state):
    _, (v1,) = make_line(runner, user)
    ws = qemu_workspace(runner, user, v1)
    if state == "deleted_version":
        v1.status = "pending_deletion"
        v1.save(update_fields=["status"])
    elif state == "busy_operation":
        ws.active_operation = "stopping"
        ws.save(update_fields=["active_operation"])
    elif state == "creating":
        ws.status = WorkspaceStatus.CREATING
        ws.save(update_fields=["status"])
    else:
        HarnessSession.objects.create(
            workspace=ws, organization_id=runner.organization_id, status="busy"
        )
    with pytest.raises(ConflictError):
        RecreateService.allocate(ws.id, v1.id, has_busy_agent=has_busy_agent)
    ws.refresh_from_db()
    assert ws.pending_base_image_instance_id is None
    assert not WorkspaceRecreateRequest.objects.exists()


def test_remove_failure_fails_workspace_keeps_target_and_allows_retry(
    service, runner, user
):
    _, (v1, v2) = make_line(runner, user, ("ready", "ready"))
    ws = qemu_workspace(runner, user, v1)
    _, _, request = RecreateService.allocate(
        ws.id, v2.id, has_busy_agent=has_busy_agent
    )
    done = drive(service, runner, request, "workspace:error", error="disk busy")
    assert done[0]["phase"] == "failed"
    assert "Retry" in done[0]["diagnostic"]
    ws.refresh_from_db()
    assert ws.status == "failed"
    assert ws.active_operation is None
    assert ws.pending_base_image_instance_id == v2.id
    assert ws.base_image_instance_id == v1.id
    _, _, retry = RecreateService.allocate(ws.id, v2.id, has_busy_agent=has_busy_agent)
    assert retry.phase == "remove"
    assert retry.final_running is True


def test_create_failure_fails_workspace_on_target_and_reset_retries(
    service, runner, user
):
    _, (v1, v2) = make_line(runner, user, ("ready", "ready"))
    ws = qemu_workspace(runner, user, v1)
    _, _, request = RecreateService.allocate(
        ws.id, v2.id, has_busy_agent=has_busy_agent
    )
    drive(service, runner, request, "workspace:removed", result="deleted")
    done = drive(service, runner, request, "workspace:error", error="no space")
    assert done[0]["phase"] == "failed"
    assert done[0].get("status") == "failed"
    ws.refresh_from_db()
    assert ws.base_image_instance_id == v2.id
    assert ws.pending_base_image_instance_id is None
    _, _, retry = RecreateService.allocate(ws.id, v2.id, has_busy_agent=has_busy_agent)
    assert retry.reason == "reset"


def test_stopped_workspace_ends_stopped_and_stop_failure_is_reported(
    service, runner, user
):
    _, (v1,) = make_line(runner, user)
    ws = qemu_workspace(runner, user, v1, status=WorkspaceStatus.STOPPED)
    _, _, request = RecreateService.allocate(
        ws.id, v1.id, has_busy_agent=has_busy_agent
    )
    assert request.final_running is False
    drive(service, runner, request, "workspace:removed", result="deleted")
    assert (
        drive(
            service,
            runner,
            request,
            "workspace:created",
            status="running",
            credentials_present=False,
        )
        == []
    )
    request.refresh_from_db()
    assert request.phase == "stop"
    done = drive(service, runner, request, "workspace:error", error="stuck")
    assert done[0]["phase"] == "completed"
    assert "stopping it failed" in done[0]["diagnostic"]


def test_heartbeat_does_not_override_status_during_recreate(service, runner, user):
    _, (v1,) = make_line(runner, user)
    ws = qemu_workspace(runner, user, v1)
    RecreateService.allocate(ws.id, v1.id, has_busy_agent=has_busy_agent)
    service.heartbeat_reconciler.handle_heartbeat(
        runner, [{"workspace_id": str(ws.id), "status": "removed"}]
    )
    ws.refresh_from_db()
    assert ws.status == "running"
    assert ws.active_operation == "resetting"
