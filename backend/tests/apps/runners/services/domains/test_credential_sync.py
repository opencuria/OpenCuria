"""Credential delivery to running workspaces and its durable acknowledgement."""

from __future__ import annotations

import asyncio
import json
import uuid
from unittest.mock import AsyncMock, Mock

import pytest
from socketio.exceptions import TimeoutError as SocketIOTimeoutError

from apps.credentials.enums import CredentialType
from apps.credentials.models import (
    Credential,
    CredentialService,
    OrgCredentialServiceActivation,
)
from apps.credentials.services.credentials import CredentialSvc, ResolvedCredentials
from apps.runners.enums import TaskType
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import LifecycleCommand, Task
from apps.runners.repositories.lifecycle import (
    NewTask,
    OperationRepository,
    TaskRepository,
)
from apps.runners.services.capture import CaptureService
from apps.runners.services.composition import RunnerService
from apps.runners.services.disposition import DispositionService
from apps.runners.services.domains.credential_sync import CredentialSyncService
from apps.runners.services.domains.workspace_lifecycle import (
    WorkspaceEdit,
    WorkspaceUpdate,
)
from apps.runners.services.recovery import RecoveryService
from common.exceptions import ConflictError
from tests.apps.runners.factories import create_env_credential, create_workspace
from tests.apps.runners.support.workflows import evidence, has_busy_agent

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def credential_sync(service: RunnerService) -> CredentialSyncService:
    """The credential sync domain of the RunnerService under test."""
    return service.credential_sync


def _credential(workspace, env_var="TOKEN", value="secret"):
    return create_env_credential(
        workspace.runner.organization,
        workspace.created_by,
        env_var=env_var,
        value=value,
    )


def _typed_credential(workspace, credential_type, value):
    """An organization credential of another delivered type."""
    service = CredentialService.objects.create(
        name=credential_type,
        slug=uuid.uuid4().hex,
        credential_type=credential_type,
        target_path="~/.codex/auth.json" if credential_type == "file" else "",
    )
    OrgCredentialServiceActivation.objects.create(
        organization=workspace.runner.organization, credential_service=service
    )
    return CredentialSvc().create_org_credential(
        organization_id=workspace.runner.organization_id,
        service_id=service.id,
        name=credential_type,
        value=value,
        user=workspace.created_by,
    )


def _oauth_grant(workspace) -> Credential:
    """A connected MCP OAuth grant: server-side only, never written to disk."""
    from apps.credentials.models import McpOAuthClientRegistration
    from apps.plugins.models import Plugin, PluginCredentialRequirement, PluginMcpServer
    from common.utils import encrypt_value

    organization = workspace.runner.organization
    url = "https://mcp.example/mcp"
    plugin = Plugin.objects.create(
        name="OAuth", slug="oauth", organization=organization
    )
    PluginMcpServer.objects.create(
        plugin=plugin,
        name="OAuth server",
        slug="oauth-server",
        transport="streamable_http",
        url=url,
        auth_type="oauth",
        oauth_requirement_key="server_auth",
    )
    service = CredentialService.objects.create(
        name="OAuth server",
        slug="oauth-server_auth-oauth",
        credential_type=CredentialType.MCP_OAUTH,
        organization=organization,
        oauth_server_url=url,
    )
    PluginCredentialRequirement.objects.create(
        plugin=plugin, key="server_auth", credential_service=service, required=True
    )
    registration = McpOAuthClientRegistration.objects.create(
        server_url=url,
        callback_url="https://backend.example/api/v1/mcp-oauth/callback/",
        issuer="https://auth.example/tenant",
        client_id="client",
        authorization_endpoint="https://auth.example/authorize",
        token_endpoint="https://auth.example/token",
    )
    token = {
        "access_token": "secret-access-token",
        "resource": url,
        "server_url": url,
        "service_id": str(service.id),
        "registration_id": str(registration.id),
    }
    return Credential.objects.create(
        user=workspace.created_by,
        service=service,
        name="Connected",
        encrypted_value=encrypt_value(json.dumps(token)),
        created_by=workspace.created_by,
        oauth_server_url=url,
        oauth_resource=url,
        oauth_registration=registration,
        oauth_status="connected",
    )


def _attach(workspace, credentials, present: bool) -> None:
    workspace.credentials.set(credentials)
    workspace.credentials_present = present
    workspace.save(update_fields=["credentials_present", "updated_at"])


async def _select(
    service, workspace, credential_ids, name: str | None = None
) -> WorkspaceUpdate:
    return await service.workspace_lifecycle.update_workspace(
        workspace.id,
        WorkspaceEdit(name=name, credential_ids=credential_ids),
        user=workspace.created_by,
        organization_id=workspace.runner.organization_id,
    )


async def test_running_selection_injects_env_file_and_ssh_material(
    service, sio_mock, workspace
):
    sio_mock.call = AsyncMock(return_value={"ok": True, "credentials_present": True})
    selected = [
        _credential(workspace, "GITHUB_TOKEN", "live-token"),
        _typed_credential(workspace, "file", '{"access_token":"abc"}'),
        _typed_credential(workspace, "ssh_key", None),
    ]

    updated = await _select(service, workspace, [c.id for c in selected])

    assert updated.workspace.credentials_present is True
    assert set(updated.workspace.credentials.values_list("id", flat=True)) == {
        c.id for c in selected
    }
    assert sio_mock.call.await_args is not None
    event, payload = sio_mock.call.await_args.args[:2]
    assert event == "task:inject_credentials"
    assert payload["env_vars"] == {"GITHUB_TOKEN": "live-token"}
    assert payload["files"][0]["target_path"] == "~/.codex/auth.json"
    assert payload["files"][0]["content"] == '{"access_token":"abc"}'
    assert payload["ssh_keys"]
    sio_mock.emit.assert_not_called()


@pytest.mark.parametrize(
    ("previous", "present", "ack", "status", "now_present"),
    [
        (False, False, {"ok": True}, "pending", False),
        (True, True, {"ok": True, "credentials_present": False}, "synced", False),
        (False, False, {"ok": False, "error": "runner failed"}, "failed", False),
        (
            True,
            True,
            {"ok": False, "error": "failed", "outcome_known": True},
            "failed",
            True,
        ),
    ],
    ids=["no-disk-ack", "ack-wins", "failed-addition", "failed-removal"],
)
async def test_presence_follows_only_the_runners_disk_acknowledgement(
    service, sio_mock, workspace, previous, present, ack, status, now_present
):
    old, new = _credential(workspace, "OLD_TOKEN"), _credential(workspace, "NEW")
    _attach(workspace, [old] if previous else [], present)
    sio_mock.call = AsyncMock(return_value=ack)

    updated = await _select(service, workspace, [] if previous else [new.id])

    assert updated.credential_sync_status == status
    workspace.refresh_from_db()
    assert workspace.credentials_present is now_present
    expected = [] if previous else [new.id]
    assert list(workspace.credentials.values_list("id", flat=True)) == expected


@pytest.mark.parametrize("keep_old", [False, True])
async def test_running_changes_send_the_whole_new_set(
    service, sio_mock, workspace, keep_old
):
    """Removed secrets are never sent; an empty set strips the material."""
    sio_mock.call = AsyncMock(return_value={"ok": True, "credentials_present": True})
    old = _credential(workspace, "OLD_TOKEN", "old-secret")
    new = _credential(workspace, "NEW_TOKEN", "new-secret")
    _attach(workspace, [old], True)

    await _select(service, workspace, [new.id] if keep_old else [])

    assert sio_mock.call.await_args is not None

    _, payload = sio_mock.call.await_args.args[:2]
    assert payload["env_vars"] == ({"NEW_TOKEN": "new-secret"} if keep_old else {})
    assert payload["files"] == payload["ssh_keys"] == []


@pytest.mark.parametrize("with_material", [False, True])
async def test_oauth_grants_never_need_a_runner_write(
    service, sio_mock, workspace, with_material
):
    sio_mock.call = AsyncMock()
    material = [_credential(workspace)] if with_material else []
    grant = _oauth_grant(workspace)
    _attach(workspace, material, with_material)

    updated = await _select(service, workspace, [c.id for c in [*material, grant]])

    assert updated.workspace.credentials_present is with_material
    assert grant.id in set(updated.workspace.credentials.values_list("id", flat=True))
    sio_mock.call.assert_not_awaited()
    sio_mock.emit.assert_not_called()


async def test_unchanged_selection_retries_only_a_missing_install(
    service, sio_mock, workspace
):
    credential = _credential(workspace)
    _attach(workspace, [credential], True)
    sio_mock.call = AsyncMock(return_value={"ok": True, "credentials_present": True})

    await _select(service, workspace, [credential.id], name="Renamed")
    sio_mock.call.assert_not_awaited()
    workspace.refresh_from_db()
    assert workspace.name == "Renamed"

    _attach(workspace, [credential], False)
    updated = await _select(service, workspace, [credential.id])
    assert (updated.workspace.credentials_present, updated.credential_sync_status) == (
        True,
        "synced",
    )
    sio_mock.call.assert_awaited_once()


@pytest.mark.parametrize("online", [False, True])
async def test_offline_or_stopped_changes_are_saved_for_later_delivery(
    service, sio_mock, runner, offline_runner, user, online
):
    """Stopped workspaces get material on resume; offline runners stay pending."""
    workspace = create_workspace(
        runner=runner if online else offline_runner,
        created_by=user,
        status="stopped" if online else "running",
        credentials_present=not online,
    )
    old, new = _credential(workspace, "OLD"), _credential(workspace, "NEW")
    workspace.credentials.set([old])

    updated = await _select(service, workspace, [new.id])

    workspace.refresh_from_db()
    assert list(workspace.credentials.values_list("id", flat=True)) == [new.id]
    assert workspace.credentials_present is not online
    if not online:
        assert updated.credential_sync_status == "pending"
    sio_mock.call.assert_not_awaited()
    sio_mock.emit.assert_not_called()


@pytest.mark.parametrize(("attached", "present"), [(True, False), (False, True)])
def test_heartbeat_requests_a_reconcile_that_writes_the_selection(
    service, credential_sync, sio_mock, workspace, attached, present
):
    credential = _credential(workspace, "GITHUB_TOKEN", "reconcile-token")
    _attach(workspace, [credential] if attached else [], present)

    sync_ids = service.heartbeat_reconciler.handle_heartbeat(
        runner=workspace.runner,
        workspaces=[{"workspace_id": str(workspace.id), "status": "running"}],
    )

    assert workspace.id in sync_ids
    assert not Task.objects.filter(type=TaskType.INJECT_CREDENTIALS).exists()
    sio_mock.emit.assert_not_called()
    asyncio.run(credential_sync.dispatch_credential_reconcile(sync_ids))
    assert sio_mock.emit.await_args is not None
    event, payload = sio_mock.emit.await_args.args[:2]
    assert event == "task:inject_credentials"
    expected = {"GITHUB_TOKEN": "reconcile-token"} if attached else {}
    assert payload["env_vars"] == expected


def test_failed_removal_is_stripped_after_the_next_heartbeat(
    service, credential_sync, sio_mock, workspace
):
    _attach(workspace, [_credential(workspace)], True)
    sio_mock.call = AsyncMock(
        return_value={"ok": False, "error": "runner failed", "outcome_known": True}
    )
    asyncio.run(_select(service, workspace, []))
    sync_ids = service.heartbeat_reconciler.handle_heartbeat(
        runner=workspace.runner,
        workspaces=[{"workspace_id": str(workspace.id), "status": "running"}],
    )
    sio_mock.emit = AsyncMock()

    asyncio.run(credential_sync.dispatch_credential_reconcile(sync_ids))

    assert sio_mock.emit.await_args is not None

    _, payload = sio_mock.emit.await_args.args[:2]
    assert payload["env_vars"] == {}
    assert payload["files"] == []
    workspace.refresh_from_db()
    assert workspace.credentials_present is True
    task = Task.objects.filter(type=TaskType.INJECT_CREDENTIALS).latest("created_at")
    credential_sync.handle_credentials_injected(
        task_id=str(task.id),
        workspace_id=str(workspace.id),
        credentials_present=False,
        runner_id=str(workspace.runner_id),
    )
    workspace.refresh_from_db()
    assert workspace.credentials_present is False


def test_only_env_file_and_ssh_credentials_count_as_delivered_material(workspace):
    organization = workspace.runner.organization
    attached = {
        kind: Credential.objects.create(
            organization=organization,
            service=CredentialService.objects.create(
                name=kind, slug=uuid.uuid4().hex, credential_type=kind
            ),
            name=kind,
            encrypted_value="ciphertext",
        )
        for kind in ("env", "file", "ssh_key", "mcp_oauth", "provider_secret")
    }
    workspace.credentials.set(attached.values())
    material = {attached[kind].id for kind in ("env", "file", "ssh_key")}

    assert CredentialSvc().workspace_material_credential_ids(workspace.id) == material
    selection = ResolvedCredentials(credentials=list(attached.values()))
    assert selection.material_ids == material


async def test_lost_ack_keeps_a_durable_fence_until_recovery_redelivers(
    service, credential_sync, sio_mock, runner, workspace
):
    workspace.credentials.add(_credential(workspace, "TOKEN", "SECRET_WRITE"))
    sio_mock.call = AsyncMock(side_effect=SocketIOTimeoutError())

    with pytest.raises(ConflictError):
        await credential_sync.dispatch_credential_inject(workspace, wait=True)

    task = Task.objects.get(type="inject_credentials", workspace=workspace)
    command = LifecycleCommand.objects.get(task=task)
    workspace.refresh_from_db()
    assert (task.status, workspace.current_task_id) == ("in_progress", task.id)
    assert "SECRET_WRITE" not in json.dumps(command.payload)
    with pytest.raises(ConflictError, match="unresolved lifecycle"):
        service.tasks.create(
            NewTask(
                task_id=uuid.uuid4(),
                runner=runner,
                workspace=workspace,
                task_type=TaskType.INJECT_CREDENTIALS,
            )
        )
    with pytest.raises(ConflictError):
        CaptureService.allocate(workspace.id, "blocked", has_busy_agent=has_busy_agent)
    # A fresh backend process redelivers and accepts the replayed result.
    command.lease_until = command.next_delivery_at = command.created_at
    command.save()
    await RecoveryService().tick(sio_mock)
    delivery = next(
        call.args[1]
        for call in sio_mock.emit.await_args_list
        if call.args[0] == "task:inject_credentials"
    )
    assert delivery["env_vars"] == {"TOKEN": "SECRET_WRITE"}
    assert RunnerService(sio_server=sio_mock).apply_operation_result(
        str(runner.id),
        "workspace:credentials_injected",
        {**delivery, "credentials_present": True, "execution_finished": True},
    )
    workspace.refresh_from_db()
    task.refresh_from_db()
    assert task.status == "completed"
    assert workspace.current_task_id is None
    assert workspace.credentials_present


def _inject_task(runner, workspace) -> Task:
    return TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.INJECT_CREDENTIALS,
            operation_payload={},
        )
    )


@pytest.mark.parametrize("proof", [None, False, True])
def test_interrupted_injection_requires_fresh_scrub_proof(runner, workspace, proof):
    task = _inject_task(runner, workspace)
    OperationRepository.intervene(task, "Interrupted credential write")
    proof_fields = {} if proof is None else {"credentials_present": proof}

    assert DispositionService.recover_inspection(
        RunnerService(),
        str(runner.id),
        runner.sid,
        {**evidence(LifecycleCommand.objects.get(task=task)), **proof_fields},
    )

    workspace.refresh_from_db()
    assert workspace.current_task_id is None
    assert workspace.credentials_present == (proof is not False)


@pytest.mark.parametrize("wrong", ["workspace", "runner", "late", "type", "flag"])
def test_callbacks_cannot_complete_unowned_or_terminal_injections(
    runner, workspace, wrong
):
    task = _inject_task(runner, workspace)
    workspace_id, runner_id, present = str(workspace.id), str(runner.id), True
    if wrong == "workspace":
        workspace_id = str(uuid.uuid4())
    elif wrong == "runner":
        runner_id = str(uuid.uuid4())
    elif wrong == "late":
        Task.objects.filter(pk=task.id).update(status="failed")
    elif wrong == "type":
        Task.objects.filter(pk=task.id).update(type="resume_workspace")
    else:
        present = None

    credential_sync: CredentialSyncService = RunnerService().credential_sync
    credential_sync.handle_credentials_injected(
        str(task.id), workspace_id, credentials_present=present, runner_id=runner_id
    )

    workspace.refresh_from_db()
    assert workspace.credentials_present is False
    assert workspace.current_task_id == task.id


async def test_an_old_session_ack_cannot_complete_the_injection(
    service, credential_sync, sio_mock, runner, workspace
):
    async def reconnect(*args, **kwargs):
        Runner.objects.filter(pk=runner.id).update(sid="replacement-session")
        return {"ok": True, "credentials_present": True}

    sio_mock.call = AsyncMock(side_effect=reconnect)

    result = await credential_sync.dispatch_credential_inject(
        workspace, resolved=ResolvedCredentials(), wait=True
    )

    assert result is None
    task = Task.objects.get(type="inject_credentials", workspace=workspace)
    workspace.refresh_from_db()
    assert (task.status, workspace.current_task_id) == ("in_progress", task.id)
    assert workspace.credentials_present is False


def test_duplicate_interruptions_notify_once(service, runner, workspace):
    task = _inject_task(runner, workspace)
    data = OperationRepository.envelope(
        LifecycleCommand.objects.get(task=task),
        {
            "task_id": str(task.id),
            "workspace_id": str(workspace.id),
            "error": "uncertain",
            "outcome_known": False,
        },
    )
    service.frontend_bus.forward_to_frontend = Mock()
    service.frontend_bus.forward_workspace_operation = Mock()

    for _ in range(2):
        assert not service.apply_operation_result(
            str(runner.id), "workspace:error", data
        )

    service.frontend_bus.forward_to_frontend.assert_called_once()
    service.frontend_bus.forward_workspace_operation.assert_called_once()


async def test_failed_injection_is_worded_from_its_code(
    service, credential_sync, sio_mock, workspace
):
    """Direct replies carry codes only; the backend words them, never runner text."""
    sio_mock.call = AsyncMock(
        return_value={
            "ok": False,
            "error": "No space left on /var/lib/opencuria/secret",
            "diagnostic_code": "insufficient_storage",
            "outcome_known": True,
            "observed_status": "running",
            "credentials_present": False,
        }
    )
    message = (
        "The runner is out of disk space. "
        "Free up storage on the runner, then try again."
    )

    with pytest.raises(ConflictError) as error:
        await credential_sync.dispatch_credential_inject(
            workspace, resolved=ResolvedCredentials(), wait=True
        )

    assert error.value.message.endswith(message)
    task = Task.objects.get(type="inject_credentials", workspace=workspace)
    workspace.refresh_from_db()
    assert (task.status, task.error) == ("failed", message)
    assert workspace.current_task_id is None
    assert workspace.lifecycle_diagnostic == message
