"""Runners reach agent state only through the harness gateway port."""

from __future__ import annotations

import types
import uuid
from datetime import timedelta
from unittest.mock import MagicMock

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.runners.models.workspaces import Task
from apps.runners.services.composition import RunnerService
from apps.runners.services.ports import RunnerRepositories
from apps.runners.services.infra.harness_gateway import get_harness_gateway
from apps.runners.tests.factories import make_line, qemu_workspace
from common.exceptions import ConflictError


class _FakeHarnessGateway:
    def __init__(self, *, busy=False):
        self.calls = []
        self.busy = busy

    def fail_streams(self, matches_workspace, error):
        self.calls.append(("fail_streams", matches_workspace, error))

    def has_busy_session(self, workspace_id):
        self.calls.append(("busy_session", workspace_id))
        return self.busy

    def busy_workspace_ids(self, workspace_ids):
        self.calls.append(("busy_workspaces", workspace_ids))
        return set(workspace_ids) if self.busy else set()


def _service(gateway) -> RunnerService:
    return RunnerService(
        harness_gateway=gateway, repositories=RunnerRepositories(workspaces=MagicMock())
    )


def test_registered_harness_gateway_is_the_harness_adapter():
    from apps.harness.runner_gateway import RunnerHarnessGateway

    assert isinstance(get_harness_gateway(), RunnerHarnessGateway)


def test_runner_disconnect_fails_only_streams_of_its_workspaces():
    gateway = _FakeHarnessGateway()
    service = _service(gateway)
    runner_id = uuid.uuid4()
    owned, foreign = uuid.uuid4(), uuid.uuid4()
    service.workspaces.get_runner_id.side_effect = lambda ws: (
        runner_id if ws == owned else uuid.uuid4()
    )

    service.stream_transport.fail_streams_for_runner("bogus")
    service.stream_transport.fail_streams_for_runner(str(runner_id))

    [(kind, matches, error)] = gateway.calls
    assert (kind, error) == ("fail_streams", f"runner {runner_id} disconnected")
    assert matches(str(owned)) is True
    assert matches(str(foreign)) is matches("not-a-uuid") is False


@pytest.mark.django_db(transaction=True)
def test_lifecycle_admissions_ask_gateway_for_busy_agents(runner, user):
    """Capture, recreate and auto-stop take the busy check from the port."""
    runner.organization.workspace_auto_stop_timeout_minutes = 1
    runner.organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    _, (v1,) = make_line(runner, user)
    workspace = qemu_workspace(runner, user, v1)
    workspace.last_activity_at = timezone.now() - timedelta(hours=1)
    workspace.save(update_fields=["last_activity_at"])
    gateway = _FakeHarnessGateway(busy=True)
    service = RunnerService(harness_gateway=gateway)

    with pytest.raises(ConflictError, match="agent is active"):
        async_to_sync(service.image_lifecycle.create_image_instance)(
            workspace.id, "capture"
        )
    with pytest.raises(ConflictError, match="agent is active"):
        async_to_sync(service.workspace_lifecycle.recreate_workspace)(
            workspace.id, v1.id
        )
    with pytest.raises(ConflictError, match="no longer eligible"):
        async_to_sync(service.workspace_lifecycle.stop_workspace)(
            workspace.id, auto_stop=True
        )

    assert gateway.calls == [("busy_session", workspace.id)] * 3
    workspace.refresh_from_db()
    assert workspace.active_operation is None
    assert not Task.objects.filter(workspace=workspace).exists()


@pytest.mark.parametrize("busy", [False, True])
def test_workspace_list_reads_activity_in_one_gateway_batch(busy):
    """A workspace list must never perform a harness query per workspace."""
    gateway = _FakeHarnessGateway(busy=busy)
    service = _service(gateway)
    workspaces = [types.SimpleNamespace(id=uuid.uuid4()) for _ in range(3)]
    service.workspaces.list_for_scope.return_value = workspaces

    assert service.runner_lifecycle.list_workspaces() == workspaces
    assert gateway.calls == [("busy_workspaces", [ws.id for ws in workspaces])]
    assert all(ws.has_active_harness_session is busy for ws in workspaces)


def test_workspace_read_propagates_activity_lookup_failure():
    """A failed activity read must never silently report an idle workspace."""
    gateway = _FakeHarnessGateway()
    gateway.busy_workspace_ids = MagicMock(side_effect=RuntimeError("unavailable"))
    service = _service(gateway)
    service.workspaces.get_by_id.return_value = types.SimpleNamespace(id=uuid.uuid4())

    with pytest.raises(RuntimeError, match="unavailable"):
        service.runner_lifecycle.get_workspace_or_none(uuid.uuid4())
