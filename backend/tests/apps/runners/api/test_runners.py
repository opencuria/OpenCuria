"""Runner REST API: registration, settings scopes, metrics and operations."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from apps.accounts.models import APIKeyPermission
from apps.runners.api import runners as runners_api
from apps.runners.enums import RunnerStatus, TaskType
from apps.runners.models.images import ImageBuildJob, ImageInstance
from apps.runners.models.runners import Runner, RunnerSystemMetrics
from apps.runners.repositories.lifecycle import NewTask, TaskRepository
from apps.runners.services.composition import get_runner_service
from common.utils import hash_token
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    api_client,
    create_built_image,
    create_image,
    create_org,
    create_runner,
    create_workspace,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(runners_api)
RUNNERS = [APIKeyPermission.RUNNERS_READ, APIKeyPermission.RUNNERS_WRITE]


def _metrics(runner: Runner, *, minutes_ago: int, cpu: float, vm_metrics=None):
    RunnerSystemMetrics.objects.create(
        runner=runner,
        timestamp=timezone.now() - timedelta(minutes=minutes_ago),
        cpu_usage_percent=cpu,
        ram_used_bytes=1,
        ram_total_bytes=2,
        disk_used_bytes=3,
        disk_total_bytes=4,
        vm_metrics=vm_metrics or {},
    )


def test_list_shows_the_organizations_runners(runner, admin, organization):
    create_runner(create_org())

    response = api_client(admin, organization, RUNNERS).get("/api/v1/runners/")

    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [str(runner.id)]


def test_create_returns_the_token_once_and_stores_its_hash(admin, organization):
    response = api_client(admin, organization, RUNNERS).post(
        "/api/v1/runners/", data={"name": "my-runner"}, content_type="application/json"
    )

    assert response.status_code == 201
    data = response.json()
    runner = Runner.objects.get(id=data["id"])
    assert data["name"] == "my-runner"
    assert runner.organization_id == organization.id
    assert runner.api_token_hash == hash_token(data["api_token"])
    assert runner.api_token_hash != data["api_token"]


@pytest.mark.parametrize(
    ("installed", "named"), [("1.0", "1.0"), ("1.1-dev.3", "1.1-dev.3"), ("main", "")]
)
def test_create_names_the_control_plane_version(
    admin, organization, settings, installed, named
):
    """The command to copy installs it; a development version has no release."""
    settings.OPENCURIA_VERSION = installed

    response = api_client(admin, organization, RUNNERS).post(
        "/api/v1/runners/", data={}, content_type="application/json"
    )

    assert response.status_code == 201
    assert response.json()["control_plane_version"] == named


@pytest.mark.parametrize(
    ("method", "path", "granted", "required"),
    [
        ("patch", "", APIKeyPermission.RUNNERS_READ, APIKeyPermission.RUNNERS_WRITE),
        (
            "get",
            "metrics/latest/",
            APIKeyPermission.WORKSPACES_READ,
            APIKeyPermission.RUNNERS_READ,
        ),
        (
            "get",
            "metrics/history/",
            APIKeyPermission.WORKSPACES_READ,
            APIKeyPermission.RUNNERS_READ,
        ),
        (
            "post",
            "rotate-token/",
            APIKeyPermission.RUNNERS_READ,
            APIKeyPermission.RUNNERS_WRITE,
        ),
        ("delete", "", APIKeyPermission.RUNNERS_READ, APIKeyPermission.RUNNERS_WRITE),
    ],
)
def test_runner_settings_and_metrics_require_runner_scopes(
    admin, organization, disconnect, method, path, granted, required
):
    """An admin's narrowly scoped key cannot change runner limits or read metrics."""
    runner = create_runner(organization, qemu_max_vcpus=8)
    url = f"/api/v1/runners/{runner.id}/{path}"
    body = (
        {"data": json.dumps({"qemu_max_vcpus": 1}), "content_type": "application/json"}
        if method == "patch"
        else {}
    )

    def call(permission):
        return getattr(api_client(admin, organization, [permission]), method)(
            url, **body
        )

    denied = call(granted)
    assert denied.status_code == 403
    assert denied.json()["code"] == "permission_denied"
    runner.refresh_from_db()
    assert runner.qemu_max_vcpus == 8
    assert call(required).status_code != 403


def test_metrics_latest_and_windowed_history(runner, admin, organization):
    client = api_client(admin, organization, RUNNERS)
    latest = f"/api/v1/runners/{runner.id}/metrics/latest/"
    before_first = client.get(latest)
    assert (before_first.status_code, before_first.json()) == (200, None)

    _metrics(runner, minutes_ago=5 * 60, cpu=1.0)
    _metrics(runner, minutes_ago=90, cpu=2.0)
    _metrics(runner, minutes_ago=30, cpu=3.0)

    assert client.get(latest).json()["cpu_usage_percent"] == 3.0
    history = client.get(f"/api/v1/runners/{runner.id}/metrics/history/?hours=2")
    assert [row["cpu_usage_percent"] for row in history.json()] == [2.0, 3.0]


def test_members_only_get_vm_metrics_of_their_workspaces(
    runner, admin, colleague, organization
):
    """Workspaces are private: other users' VM usage stays with admins."""
    own = create_workspace(runner=runner, created_by=colleague)
    other = create_workspace(runner=runner, created_by=admin)
    _metrics(
        runner,
        minutes_ago=1,
        cpu=5.0,
        vm_metrics={
            str(own.id): {"cpu_usage_percent": 1.5},
            str(other.id): {"cpu_usage_percent": 2.5},
        },
    )
    as_member = api_client(colleague, organization, [APIKeyPermission.RUNNERS_READ])
    latest = f"/api/v1/runners/{runner.id}/metrics/latest/"
    history = f"/api/v1/runners/{runner.id}/metrics/history/"

    own_metrics = {str(own.id): {"cpu_usage_percent": 1.5}}
    assert as_member.get(latest).json()["vm_metrics"] == own_metrics
    assert [row["vm_metrics"] for row in as_member.get(history).json()] == [own_metrics]
    as_admin = api_client(admin, organization, RUNNERS)
    assert set(as_admin.get(latest).json()["vm_metrics"]) == {
        str(own.id),
        str(other.id),
    }


def test_foreign_org_runner_metrics_are_not_found(admin, organization):
    foreign = create_runner(create_org())
    _metrics(foreign, minutes_ago=1, cpu=5.0)
    client = api_client(admin, organization, RUNNERS)

    for suffix in ("latest", "history"):
        response = client.get(f"/api/v1/runners/{foreign.id}/metrics/{suffix}/")
        assert response.status_code == 404
        assert response.json()["detail"] == "Runner not found"


@pytest.mark.django_db(transaction=True)
def test_operation_inspection_hides_payload_and_retry_needs_its_task_scope(
    offline_runner, owner, organization
):
    workspace = create_workspace(runner=offline_runner, created_by=owner)
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=offline_runner,
            workspace=workspace,
            task_type=TaskType.STOP_WORKSPACE,
        )
    )
    reader = api_client(owner, organization, [APIKeyPermission.RUNNERS_READ])
    retry_url = f"/api/v1/runners/operations/{task.id}/retry/"

    response = reader.get(f"/api/v1/runners/operations/{task.id}/")

    assert response.status_code == 200
    assert response.json()["evidence"]["status"] == "unknown"
    assert "payload" not in response.json()
    assert reader.post(retry_url).status_code == 403
    update = APIKeyPermission.WORKSPACES_UPDATE
    unscoped = api_client(owner, organization, [update]).post(retry_url)
    assert unscoped.status_code == 403
    assert unscoped.json()["detail"] == "Operation-specific lifecycle scope required"
    # The stop scope passes the gate; the offline runner then blocks the retry.
    scoped = api_client(owner, organization, [update, APIKeyPermission.WORKSPACES_STOP])
    assert scoped.post(retry_url).status_code == 409


def test_rotating_the_token_revokes_the_old_one_and_its_session(
    runner, admin, organization, disconnect, settings
):
    """A leaked runner token stops working and its live session is closed."""
    settings.OPENCURIA_VERSION = "1.0"
    old_hash, old_sid = runner.api_token_hash, runner.sid
    lifecycle = get_runner_service().runner_lifecycle

    response = api_client(admin, organization, RUNNERS).post(
        f"/api/v1/runners/{runner.id}/rotate-token/"
    )

    assert response.status_code == 200, response.content
    data = response.json()
    assert data["id"] == str(runner.id)
    assert data["control_plane_version"] == "1.0"
    runner.refresh_from_db()
    assert runner.api_token_hash == hash_token(data["api_token"]) != old_hash
    assert (runner.status, runner.sid) == (RunnerStatus.OFFLINE, "")
    assert not lifecycle.is_current_runner_session(str(runner.id), old_sid)
    assert lifecycle.authenticate_runner(data["api_token"]).id == runner.id
    disconnect.assert_awaited_once_with(old_sid)


def test_rotating_an_offline_runner_has_no_session_to_close(
    offline_runner, admin, organization, disconnect
):
    response = api_client(admin, organization, RUNNERS).post(
        f"/api/v1/runners/{offline_runner.id}/rotate-token/"
    )

    assert response.status_code == 200
    disconnect.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "path"), [("post", "rotate-token/"), ("delete", "")]
)
def test_only_admins_of_the_runners_organization_revoke_it(
    runner, owner, admin, organization, disconnect, method, path
):
    """Members are refused; another organization's runner does not exist."""
    old_hash = runner.api_token_hash
    foreign = create_runner(create_org())

    as_member = getattr(api_client(owner, organization, RUNNERS), method)(
        f"/api/v1/runners/{runner.id}/{path}"
    )
    as_foreign_admin = getattr(api_client(admin, organization, RUNNERS), method)(
        f"/api/v1/runners/{foreign.id}/{path}"
    )

    assert as_member.status_code == 403
    assert as_foreign_admin.status_code == 404
    assert Runner.objects.get(pk=runner.pk).api_token_hash == old_hash
    assert Runner.objects.filter(pk=foreign.pk).exists()
    disconnect.assert_not_awaited()


def test_deleting_an_unused_runner_removes_its_images_and_session(
    runner, admin, organization, disconnect
):
    """A mistyped registration goes away with its pending build and images."""
    built = create_built_image(runner, admin)
    captured = create_image(runner, admin)
    _metrics(runner, minutes_ago=1, cpu=1.0)
    old_sid = runner.sid

    response = api_client(admin, organization, RUNNERS).delete(
        f"/api/v1/runners/{runner.id}/"
    )

    assert response.status_code == 204, response.content
    assert not Runner.objects.filter(pk=runner.pk).exists()
    assert not ImageInstance.objects.filter(pk__in=[built.pk, captured.pk]).exists()
    assert not ImageBuildJob.objects.filter(runner_id=runner.pk).exists()
    disconnect.assert_awaited_once_with(old_sid)


@pytest.mark.parametrize("status", [WorkspaceStatus.RUNNING, WorkspaceStatus.DELETED])
def test_a_runner_that_hosted_workspaces_is_not_deleted(
    runner, admin, organization, disconnect, status
):
    """Deleting it would delete the workspaces' chats; rotation revokes it."""
    create_workspace(runner=runner, created_by=admin, status=status)

    response = api_client(admin, organization, RUNNERS).delete(
        f"/api/v1/runners/{runner.id}/"
    )

    assert response.status_code == 409
    assert response.json()["code"] == "runner_in_use"
    assert Runner.objects.filter(pk=runner.pk).exists()
    disconnect.assert_not_awaited()


def test_a_runner_with_an_image_deletion_in_progress_is_not_deleted(
    runner, admin, organization, disconnect
):
    create_built_image(runner, admin, status=ImageInstance.Status.DELETING)

    response = api_client(admin, organization, RUNNERS).delete(
        f"/api/v1/runners/{runner.id}/"
    )

    assert response.status_code == 409
    assert Runner.objects.filter(pk=runner.pk).exists()
