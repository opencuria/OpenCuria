"""Persistent workspace processes are captured as immutable image state."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from apps.runners.enums import ProcessStatus, TaskType
from apps.runners.models.images import ImageInstance
from apps.runners.models.workspaces import CaptureRequest, Workspace, WorkspaceProcess
from apps.runners.repositories.lifecycle import TaskRepository
from apps.runners.services.capture import CaptureService
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.process_manager import ProcessLaunch
from apps.runners.services.domains.workspace_provisioning import (
    Attachments,
    WorkspaceRequest,
)
from common.exceptions import ConflictError
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import create_workspace
from tests.apps.runners.support.workflows import has_busy_agent

API = {"name": "api", "command": "python -m server", "workdir": "/srv/api"}
WORKER = {"name": "worker", "command": "rq worker", "workdir": "/srv/worker"}


def _process(workspace, **fields) -> WorkspaceProcess:
    return WorkspaceProcess.objects.create(
        workspace=workspace, created_by=workspace.created_by, **fields
    )


def _capture(workspace, name="Snapshot", **kwargs):
    _, task = CaptureService.allocate(
        workspace.id, name, has_busy_agent=has_busy_agent, **kwargs
    )
    return task


def _publish(image: ImageInstance, task) -> None:
    """Finish a capture so its source can be captured again or deleted."""
    TaskRepository.complete(task)
    ImageInstance.objects.filter(pk=image.pk).update(
        status=ImageInstance.Status.READY, runner_ref=f"/images/{image.pk}.qcow2"
    )
    CaptureRequest.objects.filter(image=image).update(phase="completed")
    Workspace.objects.filter(pk=image.origin_workspace_id).update(active_operation=None)


def _definitions(image: ImageInstance) -> dict[str, dict[str, str]]:
    return {item["name"]: item for item in image.process_definitions}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "source_status", [WorkspaceStatus.RUNNING, WorkspaceStatus.STOPPED]
)
def test_capture_snapshots_persistent_definitions_without_runtime_state(
    runner, user, source_status
):
    """Capture records definitions before stopping, regardless of source status."""
    workspace = create_workspace(runner=runner, created_by=user, status=source_status)
    for definition, status in ((API, "running"), (WORKER, "failed")):
        _process(
            workspace, **definition, status=status, pid=3210, run_count=7, exit_code=9
        )
    _process(
        workspace, name="helper", command="x", workdir="/workspace/scratch", kind="temp"
    )

    task = _capture(workspace)

    image = ImageInstance.objects.get(origin_workspace=workspace)
    assert _definitions(image) == {"api": API, "worker": WORKER}
    assert task.type == (
        TaskType.STOP_WORKSPACE
        if source_status == WorkspaceStatus.RUNNING
        else TaskType.CREATE_IMAGE_INSTANCE
    )


@pytest.mark.django_db
def test_each_version_keeps_its_own_write_once_snapshot(runner, user):
    workspace = create_workspace(runner=runner, created_by=user, status="stopped")
    api = _process(workspace, **API)
    worker = _process(workspace, **WORKER)
    first_task = _capture(workspace)
    first = ImageInstance.objects.get(origin_workspace=workspace)
    _publish(first, first_task)

    api.command = "python -m server --v2"
    api.save(update_fields=["command"])
    worker.delete()
    _capture(workspace, captured_image_id=first.captured_image_id, message="v2")

    second = ImageInstance.objects.exclude(pk=first.pk).get(origin_workspace=workspace)
    assert (first.generation, second.generation) == (1, 2)
    first.refresh_from_db()
    assert _definitions(first) == {"api": API, "worker": WORKER}
    assert _definitions(second) == {"api": {**API, "command": "python -m server --v2"}}
    first.process_definitions[0]["command"] = "overwritten"
    with pytest.raises(ValueError, match="process definitions are immutable"):
        first.save(update_fields=["process_definitions"])


@pytest.mark.django_db(transaction=True)
async def test_new_workspaces_restore_the_snapshot_as_fresh_exited_processes(
    runner, user
):
    source = create_workspace(runner=runner, created_by=user, status="stopped")
    for definition in (API, WORKER):
        _process(source, **definition, status="running", pid=4567, run_count=12)
    task = _capture(source)
    image = ImageInstance.objects.get(origin_workspace=source)
    _publish(image, task)
    CaptureRequest.objects.filter(image=image).delete()
    # The image owns its snapshot; the source may be gone before provisioning.
    source.delete()
    sio = AsyncMock()
    service = RunnerService(sio_server=sio)

    workspace, _ = await service.workspace_provisioning.create_workspace(
        WorkspaceRequest(
            image.id, name="Restored", attachments=Attachments(credential_ids=[])
        ),
        user=user,
        organization_id=runner.organization_id,
    )

    restored = list(WorkspaceProcess.objects.filter(workspace=workspace))
    assert {p.name: (p.command, p.workdir) for p in restored} == {
        d["name"]: (d["command"], d["workdir"]) for d in (API, WORKER)
    }
    for process in restored:
        assert (process.kind, process.status, process.created_by_id) == (
            "persistent",
            ProcessStatus.EXITED,
            user.id,
        )
        assert (process.run_count, process.pid, process.log_path) == (0, None, "")
    events = [call.args[0] for call in sio.emit.await_args_list]
    assert "harness:process_start" not in events


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("change", ["start", "reconfigure", "delete"])
async def test_process_changes_after_a_stale_preflight_lose_to_capture(
    runner, user, monkeypatch, change
):
    """A capture admitted mid-request keeps both the snapshot and the row."""
    workspace = create_workspace(runner=runner, created_by=user, status="running")
    process = None
    if change != "start":
        process = _process(workspace, **API, status="exited", run_count=2)
    sio = AsyncMock()
    service = RunnerService(sio_server=sio)
    method = {
        "start": "create",
        "reconfigure": "update_for_restart",
        "delete": "delete_for_workspace",
    }[change]
    original = getattr(service.processes, method)

    def capture_first(*args, **kwargs):
        _capture(workspace, f"{change} race")
        return original(*args, **kwargs)

    monkeypatch.setattr(service.processes, method, staticmethod(capture_first))

    if change == "delete":
        assert process is not None
        attempt = service.process_manager.delete_process(workspace.id, process.id)
    else:
        attempt = service.process_manager.start_process(
            workspace.id,
            ProcessLaunch(command="python -m server --v2", name="api"),
            user=user,
        )
    with pytest.raises(ConflictError):
        await attempt

    image = ImageInstance.objects.get(origin_workspace=workspace)
    if process is None:
        assert image.process_definitions == []
        assert not WorkspaceProcess.objects.filter(workspace=workspace).exists()
    else:
        assert image.process_definitions == [API]
        process.refresh_from_db()
        assert (process.command, process.run_count) == (API["command"], 2)
    sio.emit.assert_not_awaited()
