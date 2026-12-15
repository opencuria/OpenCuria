"""REST contracts of the background-process controls used by the webapp."""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest
from django.test import RequestFactory

from apps.accounts.api_auth import API_KEY_ATTRIBUTE
from apps.accounts.models import APIKey, APIKeyPermission
from apps.runners.api import processes as process_api
from apps.runners.enums import ProcessStatus
from apps.runners.models.workspaces import WorkspaceProcess
from apps.runners.services.composition import RunnerService
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import api_client

pytestmark = pytest.mark.django_db
PROCESSES = [
    APIKeyPermission.WORKSPACES_PROCESSES_READ,
    APIKeyPermission.WORKSPACES_PROCESSES_RUN,
]
CONTROLS = [
    ("get", ""),
    ("get", "?live=true"),
    ("post", "{process_id}/stop/"),
    ("post", "{process_id}/restart/"),
    ("delete", "{process_id}/"),
]


@pytest.fixture
def client(owner, organization):
    return api_client(owner, organization, PROCESSES)


@pytest.fixture
def rpc(monkeypatch) -> AsyncMock:
    """Process RPCs of the real service; every runner call returns a pid."""
    service = RunnerService()
    rpc = AsyncMock(return_value={"pid": 4242})
    service.process_rpc.call = rpc
    monkeypatch.setattr("apps.runners.services.composition._root.service", service)
    return rpc


@pytest.fixture
def process(workspace) -> WorkspaceProcess:
    """A never-started definition, as restored from a captured image."""
    return WorkspaceProcess.objects.create(
        workspace=workspace,
        name="configured",
        command="python -m app",
        workdir="/app",
        status=ProcessStatus.EXITED,
        run_count=0,
    )


def _temp(workspace, status=ProcessStatus.RUNNING, **fields) -> WorkspaceProcess:
    return WorkspaceProcess.objects.create(
        workspace=workspace,
        name=fields.pop("name", "agent-worker"),
        command="sleep 60",
        kind="temp",
        session_id=uuid.uuid4(),
        status=status,
        pid=4242,
        **fields,
    )


def _url(workspace, suffix: str = "", process_id: object = "") -> str:
    return f"/api/v1/workspaces/{workspace.id}/processes/" + suffix.format(
        process_id=process_id
    )


def test_list_restart_stop_and_delete_a_definition(client, rpc, workspace, process):
    """Starting from the UI restarts the stored definition with a new log."""
    row = client.get(_url(workspace)).json()[0]
    assert (row["id"], row["run_count"], row["status"]) == (
        str(process.id),
        0,
        ProcessStatus.EXITED,
    )
    rpc.assert_not_awaited()
    assert client.get(_url(workspace, "?live=true")).status_code == 200
    assert rpc.await_args.kwargs["event"] == "harness:process_list"

    for run_count in (1, 2):
        started = client.post(_url(workspace, "{process_id}/restart/", process.id))
        assert started.status_code == 200
        assert started.json()["run_count"] == run_count
        assert started.json()["status"] == ProcessStatus.RUNNING
        payload = rpc.await_args.kwargs["payload"]
        assert (payload["command"], payload["workdir"]) == (
            process.command,
            process.workdir,
        )
        assert payload["log_path"] == (
            f"/workspace/.opencuria/processes/{process.id}_r{run_count}.log"
        )

    stopped = client.post(_url(workspace, "{process_id}/stop/", process.id))
    assert stopped.json()["status"] == ProcessStatus.KILLED
    assert (
        client.delete(_url(workspace, "{process_id}/", process.id)).status_code == 204
    )
    assert not WorkspaceProcess.objects.filter(id=process.id).exists()


@pytest.mark.parametrize("live", [False, True])
def test_list_hides_finished_temporary_processes(client, rpc, workspace, live):
    """Finished temps stay in agent history; running temps remain visible."""
    running = _temp(workspace, name="running")
    _temp(workspace, ProcessStatus.EXITED, name="finished")
    rpc.return_value = {"processes": [{"process_id": str(running.id), "pid": 4242}]}

    response = client.get(_url(workspace, "?live=true" if live else ""))

    assert [row["id"] for row in response.json()] == [str(running.id)]
    assert WorkspaceProcess.objects.filter(workspace=workspace).count() == 2


@pytest.mark.parametrize(("method", "suffix"), CONTROLS)
def test_controls_require_permission(owner, organization, workspace, method, suffix):
    client = api_client(owner, organization, [])

    response = getattr(client, method)(_url(workspace, suffix, uuid.uuid4()))

    assert response.status_code == 403


@pytest.mark.parametrize(("method", "suffix"), CONTROLS)
def test_controls_hide_other_users_workspaces(
    colleague, organization, rpc, workspace, process, method, suffix
):
    client = api_client(colleague, organization, PROCESSES)

    response = getattr(client, method)(_url(workspace, suffix, process.id))

    assert response.status_code == 404
    rpc.assert_not_awaited()
    process.refresh_from_db()
    assert process.run_count == 0


@pytest.mark.parametrize(("method", "suffix"), CONTROLS[2:])
def test_mutations_of_unknown_processes_are_not_found(
    client, rpc, workspace, method, suffix
):
    response = getattr(client, method)(_url(workspace, suffix, uuid.uuid4()))

    assert response.status_code == 404
    rpc.assert_not_awaited()


def test_restart_reports_and_persists_a_runner_failure(client, rpc, workspace, process):
    rpc.return_value = {"error": "spawn failed"}

    response = client.post(_url(workspace, "{process_id}/restart/", process.id))

    assert response.status_code == 409
    process.refresh_from_db()
    assert process.status == ProcessStatus.FAILED


@pytest.mark.parametrize("action", ["restart", "delete"])
@pytest.mark.parametrize("status", [ProcessStatus.RUNNING, ProcessStatus.EXITED])
@pytest.mark.django_db(transaction=True)
async def test_users_cannot_restart_or_delete_temporary_processes(
    owner, organization, rpc, workspace, action, status
):
    """Temps live only for their agent session; history rows are kept.

    The handler is called directly because the DELETE route does not declare
    its 400 response.
    """
    process = _temp(workspace, status)
    request = RequestFactory().generic(
        "POST" if action == "restart" else "DELETE",
        _url(workspace, "{process_id}/", process.id),
        HTTP_X_ORGANIZATION_ID=str(organization.id),
    )
    request.user = owner
    setattr(
        request,
        API_KEY_ATTRIBUTE,
        APIKey(user=owner, permissions=[permission.value for permission in PROCESSES]),
    )

    response = await getattr(process_api, f"{action}_process")(
        request, workspace.id, str(process.id)
    )

    assert response.status_code == 400
    assert response.value.code == "validation_error"
    process.refresh_from_db()
    assert (process.status, process.run_count) == (status, 0)
    events = [call.kwargs["event"] for call in rpc.await_args_list]
    assert events == (["harness:process_get"] if status == "running" else [])


def test_users_can_stop_a_running_temp_by_id(client, rpc, workspace):
    process = _temp(workspace)

    response = client.post(_url(workspace, "{process_id}/stop/", process.id))

    assert response.status_code == 200
    assert (response.json()["status"], response.json()["kind"]) == (
        ProcessStatus.KILLED,
        "temp",
    )
    process.refresh_from_db()
    assert process.status == ProcessStatus.KILLED
    assert client.get(_url(workspace)).json() == []


def _shared_with(workspace, sharing: str) -> None:
    workspace.sharing = sharing
    workspace.save(update_fields=["sharing"])


def _previewed(workspace) -> WorkspaceProcess:
    """A running persistent process with a web preview."""
    return WorkspaceProcess.objects.create(
        workspace=workspace,
        name="web",
        command="SECRET_TOKEN=abc npm run dev",
        workdir="/app",
        status=ProcessStatus.RUNNING,
        pid=4242,
        log_path="/workspace/.opencuria/processes/web.log",
        preview_key="previewkey234567",
    )


@pytest.mark.parametrize("live", [False, True])
def test_previews_members_see_previewed_processes_without_details(
    colleague, organization, rpc, workspace, process, live
):
    """Commands, directories, pids and logs stay with members who may use it."""
    _shared_with(workspace, WorkspaceSharing.PREVIEWS)
    previewed = _previewed(workspace)
    _temp(workspace)
    client = api_client(colleague, organization, PROCESSES)

    response = client.get(_url(workspace, "?live=true" if live else ""))

    assert response.status_code == 200
    [row] = response.json()
    assert (row["id"], row["name"], row["status"]) == (
        str(previewed.id),
        "web",
        ProcessStatus.RUNNING,
    )
    assert (row["command"], row["workdir"], row["pid"], row["log_path"]) == (
        "",
        "",
        None,
        "",
    )
    assert "SECRET_TOKEN" not in response.content.decode()
    rpc.assert_not_awaited()


@pytest.mark.parametrize(("method", "suffix"), CONTROLS[2:])
def test_previews_members_cannot_control_processes(
    colleague, organization, rpc, workspace, method, suffix
):
    _shared_with(workspace, WorkspaceSharing.PREVIEWS)
    previewed = _previewed(workspace)
    client = api_client(colleague, organization, PROCESSES)

    response = getattr(client, method)(_url(workspace, suffix, previewed.id))

    assert response.status_code == 404
    rpc.assert_not_awaited()
    assert WorkspaceProcess.objects.filter(id=previewed.id).exists()


def test_members_who_use_a_workspace_see_process_details(
    colleague, organization, rpc, workspace
):
    _shared_with(workspace, WorkspaceSharing.USE)
    previewed = _previewed(workspace)
    client = api_client(colleague, organization, PROCESSES)

    [row] = client.get(_url(workspace)).json()

    assert (row["id"], row["command"], row["pid"]) == (
        str(previewed.id),
        previewed.command,
        4242,
    )
