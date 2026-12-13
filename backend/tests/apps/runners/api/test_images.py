"""Captured images, captures, clones and recreation over REST."""

from __future__ import annotations

import json
from collections.abc import Mapping

import pytest

from apps.accounts.models import APIKeyPermission
from apps.organizations.api import organizations as organizations_api
from apps.runners.api import images as images_api
from apps.runners.api import workspaces as workspaces_api
from apps.runners.enums import ProcessStatus, TaskType
from apps.runners.models.images import ImageInstance
from apps.runners.models.workspaces import (
    CaptureRequest,
    Task,
    Workspace,
    WorkspaceProcess,
    WorkspaceRecreateRequest,
)
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    api_client,
    create_env_credential,
    make_line,
    qemu_workspace,
)
from tests.support.routes import served_by

pytestmark = pytest.mark.django_db
served = served_by(images_api, workspaces_api, organizations_api)
CLONE = [APIKeyPermission.IMAGES_CLONE]


def _post(client, url: str, payload: Mapping[str, object]):
    return client.post(url, data=json.dumps(payload), content_type="application/json")


def test_captured_images_list_versions_without_naming_workspaces(
    runner, owner, colleague, organization
):
    line, (v1, _) = make_line(runner, owner, ("ready", "ready"))
    qemu_workspace(runner, owner, v1)
    read = [APIKeyPermission.IMAGES_READ]

    response = api_client(owner, organization, read).get("/api/v1/captured-images/")

    [image] = response.json()
    assert (image["id"], image["latest_version"]) == (str(line.id), 2)
    assert (image["total_size_bytes"], image["workspace_count"]) == (300, 1)
    versions = {version["version"]: version for version in image["versions"]}
    assert versions[2]["is_latest"]
    assert versions[2]["retention"] == "latest"
    assert versions[1]["retention"] == "kept"
    assert (versions[1]["workspace_count"], versions[2]["workspace_count"]) == (1, 0)
    assert versions[2]["source_runner_id"] == str(runner.id)
    assert "Versioned" not in response.content.decode()
    assert "credential_ids" not in versions[2]
    as_colleague = api_client(colleague, organization, read)
    assert as_colleague.get("/api/v1/captured-images/").json() == []


def test_owners_rename_their_captured_images(runner, owner, colleague, organization):
    line, _ = make_line(runner, owner)
    rename = [APIKeyPermission.IMAGES_CREATE]
    url = f"/api/v1/captured-images/{line.id}/"
    body = json.dumps({"name": "Renamed"})
    json_type = "application/json"

    assert (
        api_client(colleague, organization, rename)
        .patch(url, body, content_type=json_type)
        .status_code
        == 404
    )
    response = api_client(owner, organization, rename).patch(
        url, body, content_type=json_type
    )

    assert (response.status_code, response.json()["name"]) == (200, "Renamed")


@pytest.mark.parametrize("actor", ["colleague", "admin"])
def test_captured_versions_cannot_start_other_users_workspaces(
    request, runner, owner, organization, emit, actor
):
    """A capture holds its owner's files; nobody else may start a workspace on it."""
    line, (version,) = make_line(runner, owner)
    user = request.getfixturevalue(actor)
    before = (Workspace.objects.count(), Task.objects.count())

    created = _post(
        api_client(user, organization, [APIKeyPermission.WORKSPACES_CREATE]),
        "/api/v1/workspaces/",
        {"name": "Borrowed", "image_instance_id": str(version.id)},
    )
    cloned = _post(
        api_client(user, organization, CLONE),
        f"/api/v1/captured-images/{line.id}/workspaces/",
        {"name": "Borrowed"},
    )

    assert created.status_code == cloned.status_code == 404
    assert (Workspace.objects.count(), Task.objects.count()) == before
    emit.assert_not_awaited()


@pytest.mark.django_db(transaction=True)
def test_clone_uses_the_latest_version_and_restores_only_process_definitions(
    runner, owner, organization, emit
):
    line, (first, latest) = make_line(runner, owner, ("ready", "ready"))
    definitions = [
        {"name": "api", "command": "python server.py", "workdir": "/srv/api"},
        {"name": "scheduler", "command": "celery beat", "workdir": "/srv/scheduler"},
    ]
    ImageInstance.objects.filter(pk=first.pk).update(
        process_definitions=definitions[:1]
    )
    ImageInstance.objects.filter(pk=latest.pk).update(process_definitions=definitions)
    credential = create_env_credential(
        organization, owner, env_var="SELECTED_TOKEN", value="clone-secret"
    )

    response = _post(
        api_client(owner, organization, CLONE),
        f"/api/v1/captured-images/{line.id}/workspaces/",
        {"name": "Clone", "credential_ids": [str(credential.id)]},
    )

    assert response.status_code == 202, response.content
    assert response.json()["plugin_ids"] == []
    workspace = Workspace.objects.get(pk=response.json()["workspace_id"])
    task = Task.objects.get(pk=response.json()["task_id"])
    assert task.type == TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE
    assert workspace.base_image_instance_id == latest.id
    assert list(workspace.credentials.values_list("id", flat=True)) == [credential.id]
    restored = WorkspaceProcess.objects.filter(workspace=workspace).order_by("name")
    assert [
        {"name": p.name, "command": p.command, "workdir": p.workdir} for p in restored
    ] == definitions
    for process in restored:
        assert (process.kind, process.status, process.run_count) == (
            "persistent",
            ProcessStatus.EXITED,
            0,
        )
        assert process.pid is None
        assert process.session_id is None
        assert process.created_by_id == owner.id
    # Definitions are database state; the runner only receives the create task.
    assert [call.args[1] for call in emit.await_args_list] == [
        "task:create_workspace_from_image_instance"
    ]
    assert emit.await_args.args[2]["env_vars"] == {"SELECTED_TOKEN": "clone-secret"}


@pytest.mark.parametrize("problem", ["no_permission", "offline", "no_ready_version"])
def test_clone_failures_create_nothing(runner, owner, organization, emit, problem):
    line, _ = make_line(
        runner, owner, ("failed",) if problem == "no_ready_version" else ("ready",)
    )
    if problem == "offline":
        runner.status = "offline"
        runner.save(update_fields=["status"])
    client = api_client(
        owner, organization, [] if problem == "no_permission" else CLONE
    )
    before = (Workspace.objects.count(), Task.objects.count())

    response = _post(
        client, f"/api/v1/captured-images/{line.id}/workspaces/", {"name": "Clone"}
    )

    assert response.status_code == (403 if problem == "no_permission" else 409)
    if problem != "no_permission":
        expected = "runner_offline" if problem == "offline" else "conflict"
        assert response.json()["code"] == expected
    assert (Workspace.objects.count(), Task.objects.count()) == before


def _capture(client, workspace):
    return _post(
        client, f"/api/v1/workspaces/{workspace.id}/image-instances/", {"name": "Copy"}
    )


@pytest.mark.parametrize("running", [False, True])
def test_capture_keeps_the_source_running_state(
    workspace, owner, organization, running
):
    workspace.status = WorkspaceStatus.RUNNING if running else WorkspaceStatus.STOPPED
    workspace.save(update_fields=["status"])
    client = api_client(owner, organization, [APIKeyPermission.IMAGES_CREATE])

    response = _capture(client, workspace)

    assert response.status_code == 202, response.content
    capture = CaptureRequest.objects.get(workspace=workspace)
    assert capture.prior_running is running
    assert capture.phase == ("stop" if running else "capture")
    assert response.json()["task_id"] == str(capture.child_id)
    busy = _capture(client, workspace)
    assert (busy.status_code, busy.json()["code"]) == (409, "conflict")
    assert CaptureRequest.objects.count() == 1


def test_capture_needs_the_scope_and_the_owner(
    workspace, owner, colleague, organization
):
    denied = _capture(api_client(owner, organization, []), workspace)
    hidden = _capture(
        api_client(colleague, organization, [APIKeyPermission.IMAGES_CREATE]), workspace
    )

    assert (denied.status_code, hidden.status_code) == (403, 404)
    assert not CaptureRequest.objects.exists()


def test_recreate_needs_the_owner_the_delete_scope_and_an_online_runner(
    runner, owner, colleague, organization
):
    _, (version,) = make_line(runner, owner)
    workspace = qemu_workspace(runner, owner, version)
    url = f"/api/v1/workspaces/{workspace.id}/recreate/"
    body = {"image_id": str(version.id)}
    delete = [APIKeyPermission.WORKSPACES_DELETE]

    update_only = api_client(owner, organization, [APIKeyPermission.WORKSPACES_UPDATE])
    assert _post(update_only, url, body).status_code == 403
    assert (
        _post(api_client(colleague, organization, delete), url, body).status_code == 404
    )
    runner.status = "offline"
    runner.save(update_fields=["status"])
    offline = _post(api_client(owner, organization, delete), url, body)
    assert (offline.status_code, offline.json()["code"]) == (409, "runner_offline")
    assert not WorkspaceRecreateRequest.objects.exists()
    runner.status = "online"
    runner.save(update_fields=["status"])

    accepted = _post(api_client(owner, organization, delete), url, body)

    assert accepted.status_code == 202, accepted.content
    assert accepted.json()["active_operation"] == "resetting"
    assert _post(api_client(owner, organization, delete), url, body).status_code == 409


def test_retention_policy_is_admin_only_partial_and_validated(
    owner, admin, organization
):
    organization.workspace_auto_stop_timeout_minutes = 30
    organization.save()
    url = f"/api/v1/organizations/{organization.id}/workspace-policy/"
    write = [APIKeyPermission.ORGANIZATIONS_WRITE]

    def patch(user, keep):
        return api_client(user, organization, write).patch(
            url,
            data=json.dumps({"image_versions_to_keep": keep}),
            content_type="application/json",
        )

    assert patch(owner, 5).status_code == 403
    assert patch(admin, 0).status_code == 400
    assert patch(admin, 4).status_code == 200
    organization.refresh_from_db()
    assert organization.image_versions_to_keep == 4
    assert organization.workspace_auto_stop_timeout_minutes == 30
