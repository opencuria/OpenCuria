"""Runner read behavior across presence, workspace visibility and recovery."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from django.utils import timezone

from apps.organizations.models import Organization
from apps.runners.domain.runner_presence import RunnerRegistration
from apps.runners.enums import RunnerStatus, TaskType
from apps.runners.models.images import (
    ImageBuildJob,
    ImageDefinition,
)
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import (
    LifecycleCommand,
    Task,
)
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.runner_lifecycle import RunnerLifecycleService
from apps.runners.services.recovery import RecoveryService
from common.exceptions import ConflictError
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_user, create_workspace

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("connection", ["current", "unknown", "superseded", "offline"])
def test_disconnect_only_affects_the_current_online_session(
    runner, monkeypatch, connection
) -> None:
    """Unknown, stale and already-offline sessions have no disconnect effects."""
    sid = runner.sid
    if connection == "superseded":
        runner.sid = "replacement-session"
    elif connection == "offline":
        runner.status = RunnerStatus.OFFLINE
    elif connection == "unknown":
        sid = "unknown-session"
    runner.save()
    service = RunnerService()
    notify = Mock()
    monkeypatch.setattr(
        service.frontend_bus, "forward_runner_status_to_frontend", notify
    )

    disconnected = service.runner_lifecycle.unregister_runner(sid)

    runner.refresh_from_db()
    if connection == "current":
        assert disconnected == str(runner.id)
        assert runner.status == RunnerStatus.OFFLINE
        assert runner.sid == ""
        notify.assert_called_once_with(runner, "offline")
    else:
        assert disconnected is None
        assert runner.status == (
            RunnerStatus.OFFLINE if connection == "offline" else RunnerStatus.ONLINE
        )
        assert runner.sid == (
            "replacement-session" if connection == "superseded" else "test-sid-123"
        )
        notify.assert_not_called()


def test_a_runner_that_is_back_already_is_shown_online_last(
    runner, monkeypatch
) -> None:
    """The online event of its next session (at another API) may have come first."""
    service = RunnerService()
    shown: list[str] = []

    def notify(_runner: Runner, status: str) -> None:
        if not shown:
            Runner.objects.filter(id=runner.id).update(
                status=RunnerStatus.ONLINE, sid="next"
            )
        shown.append(status)

    monkeypatch.setattr(
        service.frontend_bus, "forward_runner_status_to_frontend", notify
    )
    service.runner_lifecycle.unregister_runner(runner.sid)
    assert shown == ["offline", "online"]


def test_a_connection_shows_the_runner_online_to_frontends(
    offline_runner, monkeypatch
) -> None:
    """A reconnected runner's workspaces leave the offline state in open clients."""
    service = RunnerService()
    notify = Mock()
    monkeypatch.setattr(
        service.frontend_bus, "forward_runner_status_to_frontend", notify
    )

    runner = service.runner_lifecycle.connect_runner(offline_runner, sid="new-sid")

    assert runner.status == RunnerStatus.ONLINE
    assert runner.sid == "new-sid"
    notify.assert_called_once_with(runner, "online")


def test_a_registration_records_the_runner_and_its_epochs(runner) -> None:
    service = RunnerService()
    registration = RunnerRegistration("process-1", "1.2", ("requests.replay",))
    lifecycle = service.runner_lifecycle

    outdated = lifecycle.register_runner(
        runner.id, "earlier", registration, desktop_epoch="lease"
    )
    assert outdated is None
    assert service.session_store.state.runner_epochs == {}

    registered = lifecycle.register_runner(
        runner.id, runner.sid, registration, desktop_epoch="lease"
    )
    assert registered is not None
    assert registered.version == "1.2"
    assert service.session_store.state.runner_epochs == {str(runner.id): "lease"}
    assert service.session_store.state.runner_processes == {str(runner.id): "process-1"}


@pytest.mark.parametrize(
    "scope", ["all", "organization", "runner", "runner_of_other_org"]
)
@pytest.mark.parametrize("visible_only", [False, True])
def test_workspace_listing_preserves_scope_viewer_and_order(
    runner, offline_runner, user, scope, visible_only
) -> None:
    """Runner and organization scopes apply together; viewers filter every scope.

    A viewer sees their own workspaces and those shared with members; callers
    scope the listing to an organization the viewer belongs to.
    """
    other_user = create_user("other-owner")
    foreign_org = Organization.objects.create(name="Foreign", slug="foreign")
    foreign_runner = Runner.objects.create(
        name="Foreign", organization=foreign_org, api_token_hash="foreign-token"
    )
    rows = [
        create_workspace(
            runner=host, name="Workspace", created_by=owner, sharing=sharing
        )
        for host in (runner, offline_runner, foreign_runner)
        for owner, sharing in (
            (user, WorkspaceSharing.PRIVATE),
            (other_user, WorkspaceSharing.PRIVATE),
            (other_user, WorkspaceSharing.PREVIEWS),
        )
    ]
    filters = {}
    if scope == "organization":
        filters["organization_id"] = runner.organization_id
    elif scope in {"runner", "runner_of_other_org"}:
        filters["runner_id"] = runner.id
        if scope == "runner_of_other_org":
            filters["organization_id"] = foreign_org.id
    if visible_only:
        filters["visible_to"] = user
    expected = [
        row.id
        for row in reversed(rows)
        if scope != "runner_of_other_org"
        and (
            not visible_only
            or row.created_by_id == user.id
            or row.sharing != WorkspaceSharing.PRIVATE.value
        )
        and (scope != "organization" or row.runner_id != foreign_runner.id)
        and (scope != "runner" or row.runner_id == runner.id)
    ]

    lifecycle: RunnerLifecycleService = RunnerService().runner_lifecycle
    result = lifecycle.list_workspaces(**filters)

    assert [row.id for row in result] == expected
    assert all(hasattr(row, "has_active_harness_session") for row in result)


@pytest.mark.parametrize("status", ["online", "offline"])
def test_runner_status_events_preserve_workspace_recipients(
    runner, offline_runner, user, monkeypatch, status
) -> None:
    """Only removed/failed workspaces are excluded, and runner scope is exact."""
    workspaces = [
        create_workspace(runner=runner, name=state, status=state, created_by=user)
        for state in WorkspaceStatus.values
    ]
    create_workspace(runner=offline_runner, name="Other runner", created_by=user)
    forwarded = Mock()
    service = RunnerService()
    monkeypatch.setattr(service.frontend_bus, "forward_to_frontend", forwarded)

    service.frontend_bus.forward_runner_status_to_frontend(runner, status)

    assert [call.args for call in forwarded.call_args_list] == [
        (
            f"runner:{status}",
            {"workspace_id": str(row.id), "runner_id": str(runner.id)},
            str(row.id),
        )
        for row in reversed(workspaces)
        if row.status not in {WorkspaceStatus.DELETED, WorkspaceStatus.FAILED}
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("child_status", ImageBuildJob.Status.values)
async def test_restore_failed_definition_waits_only_for_its_live_deletions(
    runner, child_status
) -> None:
    """Pending/deleting child jobs block restore; all other child states allow it."""
    definition = ImageDefinition.objects.create(
        organization=runner.organization,
        name="Restore",
        status=ImageDefinition.Status.DELETE_FAILED,
    )
    ImageBuildJob.objects.create(
        image_definition=definition, runner=runner, status=child_status
    )
    other = ImageDefinition.objects.create(
        organization=runner.organization, name="Unrelated"
    )
    ImageBuildJob.objects.create(
        image_definition=other, runner=runner, status=ImageBuildJob.Status.DELETING
    )
    blocked = child_status in {
        ImageBuildJob.Status.PENDING_DELETION,
        ImageBuildJob.Status.DELETING,
    }

    if blocked:
        with pytest.raises(ConflictError, match="removal is still in progress"):
            await RunnerService().image_lifecycle.activate_image_definition(
                definition.id
            )
    else:
        await RunnerService().image_lifecycle.activate_image_definition(definition.id)

    definition.refresh_from_db()
    assert definition.status == (
        ImageDefinition.Status.DELETE_FAILED
        if blocked
        else ImageDefinition.Status.ACTIVE
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("phase", "runner_status", "sid", "inspect"),
    [
        ("intervention", "online", "connected", True),
        ("intervention", "online", "", False),
        ("intervention", "offline", "connected", False),
        ("intent", "online", "connected", False),
        ("executing", "online", "connected", False),
        ("result", "online", "connected", False),
    ],
)
async def test_recovery_inspects_only_interventions_on_connected_online_runners(
    runner, phase, runner_status, sid, inspect
) -> None:
    """Inspection preserves the attempt envelope even when the task has failed."""
    runner.status = runner_status
    runner.sid = sid
    runner.last_heartbeat_at = timezone.now()
    runner.save()
    task = Task.objects.create(
        runner=runner, type=TaskType.STOP_WORKSPACE, status="failed"
    )
    command = LifecycleCommand.objects.create(
        task=task,
        phase=phase,
        target="original-target",
        attempt=3,
        deadline_at=timezone.now() + timedelta(hours=2),
    )
    transport = AsyncMock()

    await RecoveryService().tick(transport)

    if inspect:
        transport.emit.assert_awaited_once_with(
            "operation:inspect_request",
            {
                "operation_id": str(command.task_id),
                "attempt": 3,
                "target": "original-target",
                "runner_id": str(runner.id),
            },
            room=sid,
        )
    else:
        transport.emit.assert_not_awaited()


def test_the_bootstrap_runner_is_created_or_takes_the_named_token() -> None:
    org = Organization.objects.create(name="Boot", slug="boot")
    lifecycle = RunnerService().runner_lifecycle

    runner = lifecycle.ensure_runner(name="local", organization=org, token="first")
    assert runner.api_token_hash == hash_token("first")

    same = lifecycle.ensure_runner(name="local", organization=org, token="second")
    runner.refresh_from_db()
    assert same.pk == runner.pk
    assert runner.api_token_hash == hash_token("second")
    assert Runner.objects.filter(organization=org).count() == 1
