"""Capture notifications use the real bus and committed lifecycle projection."""

import asyncio
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django.db import transaction

from apps.credentials.services.credentials import CredentialSvc
from apps.runners.models.workspaces import (
    CaptureRequest,
    LifecycleCommand,
    WorkspaceRecreateRequest,
)
from apps.runners.repositories.lifecycle import OperationRepository
from apps.runners.services.capture import CaptureService
from apps.runners.services.recovery import RecoveryService
from tests.apps.runners.support.workflows import has_busy_agent, required, result

pytestmark = pytest.mark.django_db(transaction=True)


def operation_payload(workspace, diagnostic="", intervention=False):
    return {
        "workspace_id": str(workspace.id),
        "active_operation": None,
        "intervention_required": intervention,
        "lifecycle_diagnostic": diagnostic,
    }


def test_unknown_result_notifies_only_after_commit(
    service, frontend, runner, workspace
):
    workspace.save()
    _, child = CaptureService.allocate(
        workspace.id, "capture", has_busy_agent=has_busy_agent
    )
    diagnostic = (
        "Operation interrupted; automatic recovery will verify the runner state."
    )
    with transaction.atomic():
        assert not result(
            service,
            runner,
            child,
            "workspace:error",
            error="scrub unknown",
            execution_finished=True,
            outcome_known=False,
        )
        frontend.assert_not_called()
        workspace.refresh_from_db()
        assert workspace.intervention_required
        assert workspace.current_task_id == child.id
    assert frontend.await_count == 2
    frontend.assert_any_await(
        "workspace:operation_changed",
        operation_payload(workspace, diagnostic, True),
        str(workspace.id),
    )
    frontend.assert_any_await(
        "workspace:error",
        {
            "workspace_id": str(workspace.id),
            "task_id": str(child.id),
            "error": diagnostic,
        },
        str(workspace.id),
    )


@pytest.mark.parametrize("phase", ["stop", "capture", "resume"])
def test_child_result_rollback_discards_changes_and_events(
    service, frontend, runner, workspace, phase
):
    workspace.credentials_present = True
    workspace.save()
    _, child = CaptureService.allocate(
        workspace.id, "capture", has_busy_agent=has_busy_agent
    )
    request = CaptureRequest.objects.get(workspace=workspace)
    if phase in {"capture", "resume"}:
        assert result(
            service, runner, child, "workspace:stopped", credentials_present=False
        )
        assert CaptureService.tick() == []
        request.refresh_from_db()
    if phase == "resume":
        assert result(
            service,
            runner,
            request.child,
            "image_instance:created",
            image_ref="/capture.qcow2",
            name="capture",
            size_bytes=123,
        )
        # A blocked replacement resumes the unchanged source workspace.
        with patch.object(
            CredentialSvc,
            "resolve_workspace_credentials",
            side_effect=RuntimeError("credential revoked"),
        ):
            assert CaptureService.tick() == []
        request.refresh_from_db()
    child = required(request.child)
    workspace.refresh_from_db()
    request.image.refresh_from_db()
    before_command_phase = LifecycleCommand.objects.get(task=child).phase
    before_workspace = {
        f.attname: getattr(workspace, f.attname)
        for f in workspace._meta.concrete_fields
    }
    before_image = {
        f.attname: getattr(request.image, f.attname)
        for f in request.image._meta.concrete_fields
    }
    frontend.reset_mock()
    event, extra = {
        "stop": ("workspace:stopped", {"credentials_present": False}),
        "capture": (
            "image_instance:created",
            {
                "image_ref": "/capture.qcow2",
                "name": "capture",
                "size_bytes": 123,
            },
        ),
        "resume": ("workspace:resumed", {"credentials_present": False}),
    }[phase]

    def apply_then_roll_back() -> None:
        with transaction.atomic():
            assert result(service, runner, child, event, **extra)
            child.refresh_from_db()
            workspace.refresh_from_db()
            assert child.status == "completed"
            assert workspace.current_task_id is None
            frontend.assert_not_called()
            raise RuntimeError("intentional rollback")

    with pytest.raises(RuntimeError, match="intentional rollback"):
        apply_then_roll_back()
    frontend.assert_not_called()
    workspace.refresh_from_db()
    request.image.refresh_from_db()
    child.refresh_from_db()
    assert child.status == "pending"
    assert LifecycleCommand.objects.get(task=child).phase == before_command_phase
    assert {
        f.attname: getattr(workspace, f.attname)
        for f in workspace._meta.concrete_fields
    } == before_workspace
    assert {
        f.attname: getattr(request.image, f.attname)
        for f in request.image._meta.concrete_fields
    } == before_image


def test_deadline_intervention_tick_and_recovery_flags(
    service, frontend, sio_mock, workspace, monkeypatch
):
    workspace.save()
    _, child = CaptureService.allocate(
        workspace.id, "capture", has_busy_agent=has_busy_agent
    )
    diagnostic = "Unknown capture deadline"
    OperationRepository.intervene(child, diagnostic)
    notification = {
        "workspace_id": str(workspace.id),
        "phase": "intervention",
        "diagnostic": "Unknown child outcome; exact journal reconciliation required",
    }

    def probe_then_roll_back() -> None:
        with transaction.atomic():
            assert CaptureService.tick() == [notification]
            assert CaptureService.tick() == []
            raise RuntimeError("notification probe")

    # Probe the notification without consuming it before recovery can publish it.
    with pytest.raises(RuntimeError, match="notification probe"):
        probe_then_roll_back()
    monkeypatch.setattr(
        "apps.runners.services.composition.RunnerService", lambda transport: service
    )
    async_to_sync(RecoveryService().tick)(sio_mock)
    assert CaptureService.tick() == []
    frontend.assert_any_await(
        "workspace:operation_changed",
        operation_payload(workspace, diagnostic, True),
        str(workspace.id),
    )
    frontend.assert_any_await(
        "workspace:error",
        {"workspace_id": str(workspace.id), "error": notification["diagnostic"]},
        str(workspace.id),
    )


def test_completed_duplicate_ticks_notify_exactly_once(
    service, frontend, sio_mock, runner, stopped_workspace, monkeypatch
):
    workspace = stopped_workspace
    workspace.save()
    _, child = CaptureService.allocate(
        workspace.id, "capture", has_busy_agent=has_busy_agent
    )
    assert result(
        service,
        runner,
        child,
        "image_instance:created",
        image_ref="/capture.qcow2",
        name="capture",
        size_bytes=123,
    )
    # A capture result reaches /frontend only as an operation change; the
    # image_instance:created/failed events are not part of the client API.
    assert {c.args[0] for c in frontend.await_args_list} == {
        "workspace:operation_changed"
    }
    monkeypatch.setattr(
        "apps.runners.services.composition.RunnerService", lambda transport: service
    )
    async_to_sync(RecoveryService().tick)(sio_mock)
    assert CaptureRequest.objects.get(workspace=workspace).phase == "completed"
    recreate = WorkspaceRecreateRequest.objects.get(workspace=workspace)
    for event, extra in [
        ("workspace:removed", {"result": "deleted"}),
        ("workspace:created", {"status": "running", "credentials_present": False}),
        ("workspace:stopped", {"credentials_present": False}),
    ]:
        recreate.refresh_from_db()
        assert result(service, runner, recreate.child, event, **extra)
        frontend.reset_mock()
        async_to_sync(RecoveryService().tick)(sio_mock)
    recreate.refresh_from_db()
    workspace.refresh_from_db()
    assert recreate.phase == "completed"
    assert workspace.status == "stopped"
    operations = [
        c
        for c in frontend.await_args_list
        if c.args[0] == "workspace:operation_changed"
    ]
    assert [c.args[1] for c in operations] == [operation_payload(workspace)]
    frontend.reset_mock()
    assert CaptureService.tick() == []
    async_to_sync(RecoveryService().tick)(sio_mock)
    frontend.assert_not_called()


@pytest.mark.asyncio
async def test_async_operation_projection_without_unsafe_orm(
    service, frontend, workspace
):
    from asgiref.sync import sync_to_async

    def allocate():
        workspace.save()
        CaptureService.allocate(workspace.id, "capture", has_busy_agent=has_busy_agent)

    await sync_to_async(allocate)()
    service.frontend_bus.forward_workspace_operation(str(workspace.id), None)
    # Await the scheduled projection rather than permitting ORM access on the loop.
    pending = asyncio.all_tasks() - {asyncio.current_task()}
    await asyncio.gather(*pending)
    frontend.assert_awaited_once_with(
        "workspace:operation_changed",
        {
            "workspace_id": str(workspace.id),
            "active_operation": "capturing_image",
            "intervention_required": False,
            "lifecycle_diagnostic": "",
        },
        str(workspace.id),
    )


@pytest.mark.asyncio
async def test_async_operation_delivery_stays_on_original_loop(
    service, workspace, monkeypatch
):
    """Delivery can re-enter the sync executor without a cross-loop bounce."""
    from asgiref.sync import sync_to_async

    loop = asyncio.get_running_loop()
    delivered = loop.create_future()

    def unexpected_bridge(*args, **kwargs):
        raise AssertionError("Async delivery must not bounce through async_to_sync")

    monkeypatch.setattr(
        "apps.runners.services.infra.frontend_bus.async_to_sync", unexpected_bridge
    )

    async def emit(event, payload, workspace_id):
        on_loop = asyncio.get_running_loop() is loop
        # Frontend delivery may itself need synchronous repository access.
        projected = await sync_to_async(service.workspaces.get_by_id)(workspace_id)
        delivered.set_result((on_loop, event, payload, workspace_id, projected))

    monkeypatch.setattr("common.realtime.emit_to_frontend", emit)

    # Capture only this projection task, not unrelated tasks on pytest's loop.
    tasks = []
    create_task = loop.create_task

    def capture_task(coro):
        task = create_task(coro)
        tasks.append(task)
        return task

    with monkeypatch.context() as patch:
        patch.setattr(loop, "create_task", capture_task)
        service.frontend_bus.forward_workspace_operation(str(workspace.id), None)

    assert len(tasks) == 1
    await asyncio.wait_for(asyncio.gather(*tasks, delivered), timeout=5)
    on_loop, event, payload, workspace_id, projected = delivered.result()
    assert on_loop
    assert str(projected.id) == workspace_id
    assert event == "workspace:operation_changed"
    assert payload == operation_payload(workspace)
