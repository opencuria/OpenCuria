"""Runners reach agent state only through the harness gateway port."""

from __future__ import annotations

import types
import uuid
from datetime import timedelta
from unittest.mock import MagicMock, Mock

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from apps.runners.models.workspaces import Task
from apps.runners.repositories.workspaces import WorkspaceRepository
from apps.runners.services.composition import RunnerService
from apps.runners.services.infra.harness_gateway import get_harness_gateway
from apps.runners.services.ports import RunnerRepositories
from common.exceptions import ConflictError
from tests.apps.runners.factories import make_line, qemu_workspace
from tests.apps.runners.support.workflows import mocked_repository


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


def _service(gateway) -> tuple[RunnerService, Mock]:
    """The runner service over a harness gateway and mocked workspace reads."""
    workspaces = Mock()
    service = RunnerService(
        harness_gateway=gateway,
        repositories=RunnerRepositories(
            workspaces=mocked_repository(WorkspaceRepository, workspaces)
        ),
    )
    return service, workspaces


def test_registered_harness_gateway_is_the_harness_adapter():
    from apps.harness.runner_gateway import RunnerHarnessGateway

    assert isinstance(get_harness_gateway(), RunnerHarnessGateway)


def test_runner_disconnect_fails_only_streams_of_its_workspaces():
    gateway = _FakeHarnessGateway()
    service, workspaces = _service(gateway)
    runner_id = uuid.uuid4()
    owned, foreign = uuid.uuid4(), uuid.uuid4()
    workspaces.get_runner_id.side_effect = lambda ws: (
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
    # The fake implements only what admission reads; the Mock wrapper stands in
    # for the whole port and fails on anything else.
    service = RunnerService(harness_gateway=Mock(wraps=gateway))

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
    service, repository = _service(gateway)
    workspaces = [types.SimpleNamespace(id=uuid.uuid4()) for _ in range(3)]
    repository.list_for_scope.return_value = workspaces

    assert service.runner_lifecycle.list_workspaces() == workspaces
    assert gateway.calls == [("busy_workspaces", [ws.id for ws in workspaces])]
    assert all(ws.has_active_harness_session is busy for ws in workspaces)


def test_workspace_read_propagates_activity_lookup_failure():
    """A failed activity read must never silently report an idle workspace."""
    gateway = _FakeHarnessGateway()
    gateway.busy_workspace_ids = MagicMock(side_effect=RuntimeError("unavailable"))
    service, workspaces = _service(gateway)
    workspaces.get_by_id.return_value = types.SimpleNamespace(id=uuid.uuid4())

    with pytest.raises(RuntimeError, match="unavailable"):
        service.runner_lifecycle.get_workspace_or_none(uuid.uuid4())
