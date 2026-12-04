"""Workspace creation and cloning: image selection, tenancy and atomicity."""

from __future__ import annotations

import uuid

import pytest
from pydantic import ValidationError

from apps.runners.enums import TaskStatus, TaskType
from apps.runners.models.images import ImageInstance
from apps.runners.models.workspaces import LifecycleCommand, Task, Workspace
from apps.runners.schemas.workspaces import WorkspaceCreateIn
from apps.runners.services.domains.workspace_provisioning import (
    Attachments,
    WorkspaceRequest,
)
from apps.runners.tests.factories import (
    capture_version_fields,
    create_built_image,
    create_env_credential,
    create_image,
    create_org,
    create_runner,
    create_workspace,
)
from common.exceptions import ConflictError, NotFoundError
from common.workspace_lifecycle import WorkspaceOperation, WorkspaceStatus

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    "repo",
    [
        "https://oauth2:glpat-secret@gitlab.com/acme/api.git",
        "ssh://git:secret@github.com/acme/api.git",
        "git:secret@github.com:acme/api.git",
        "http://github.com/acme/api.git",
        "file:///srv/repo",
        "--upload-pack=touch /tmp/x",
    ],
)
def test_repositories_reject_embedded_credentials_and_other_schemes(repo):
    with pytest.raises(ValidationError, match="credential"):
        WorkspaceCreateIn(name="w", repos=[repo], image_instance_id=uuid.uuid4())


def test_repositories_accept_https_and_ssh_addresses():
    repos = [
        "https://github.com/acme/api.git",
        "ssh://git@github.com:2222/acme/api.git",
        "git@github.com:acme/api.git",
    ]

    payload = WorkspaceCreateIn(name="w", repos=repos, image_instance_id=uuid.uuid4())

    assert payload.repos == repos


async def _create(service, runner, user, image_id, **fields):
    return await service.workspace_provisioning.create_workspace(
        WorkspaceRequest(
            **{"image_instance_id": image_id, "name": "New workspace", **fields}
        ),
        user=user,
        organization_id=runner.organization_id,
    )


async def test_create_pins_the_image_and_dispatches_a_durable_command(
    service, sio_mock, runner, user, frontend
):
    image = create_built_image(runner, user)

    workspace, task = await _create(
        service, runner, user, image.id, repos=["https://github.com/test/repo"]
    )

    assert workspace.status == WorkspaceStatus.CREATING
    assert (task.type, task.status) == (
        TaskType.CREATE_WORKSPACE,
        TaskStatus.IN_PROGRESS,
    )
    _, payload = sio_mock.emit.await_args.args[:2]
    assert payload["env_vars"] == {}
    assert payload["files"] == payload["ssh_keys"] == []
    command = task.lifecyclecommand
    assert command.event == "task:create_workspace"
    assert command.payload["repos"] == ["https://github.com/test/repo"]
    workspace.refresh_from_db()
    assert workspace.base_image_instance_id == image.id
    # Other clients of the owner list the new workspace without a subscription.
    [announced] = [
        call
        for call in frontend.await_args_list
        if call.args[0] == "workspace:status_changed"
    ]
    assert announced.args[1] == {
        "workspace_id": str(workspace.id),
        "status": "creating",
        "credentials_present": False,
        "task_id": str(task.id),
    }
    assert announced.kwargs == {"user_id": str(user.id)}


async def test_create_without_a_runner_session_keeps_the_durable_intent(
    service, runner, user
):
    runner.sid = ""
    runner.save(update_fields=["sid"])

    workspace, task = await _create(
        service, runner, user, create_built_image(runner, user).id
    )

    task.refresh_from_db()
    workspace.refresh_from_db()
    assert task.status == TaskStatus.IN_PROGRESS
    assert LifecycleCommand.objects.get(task=task).event == "task:create_workspace"
    assert workspace.current_task_id == task.id
    assert workspace.active_operation == WorkspaceOperation.CREATING


async def test_create_rejects_credential_urls_before_persisting(
    service, sio_mock, runner, user
):
    """MCP and other service callers get the same repository URL rules."""
    with pytest.raises(ValueError, match="credential"):
        await _create(
            service,
            runner,
            user,
            uuid.uuid4(),
            repos=["https://user:token@gitlab.com/acme/api.git"],
        )

    assert not await Workspace.objects.aexists()
    sio_mock.emit.assert_not_called()


@pytest.mark.parametrize(
    ("image", "error"),
    [
        ("none", ConflictError),
        ("unknown", NotFoundError),
        ("foreign_build", NotFoundError),
        ("foreign_capture", NotFoundError),
        ("other_runner", ConflictError),
    ],
)
async def test_create_needs_a_visible_image_on_the_selected_runner(
    service, sio_mock, runner, user, image, error
):
    foreign_runner = create_runner(create_org())
    fields = {}
    if image == "unknown":
        fields["image_instance_id"] = uuid.uuid4()
    elif image == "foreign_build":
        fields["image_instance_id"] = create_built_image(foreign_runner, user).id
    elif image == "foreign_capture":
        origin = create_workspace(runner=foreign_runner, created_by=user)
        fields["image_instance_id"] = create_image(
            foreign_runner, user, origin_workspace=origin
        ).id
    elif image == "other_runner":
        fields["image_instance_id"] = create_built_image(runner, user).id
        fields["runner_id"] = create_runner(runner.organization).id

    with pytest.raises(error):
        await _create(
            service, runner, user, fields.pop("image_instance_id", None), **fields
        )

    assert not await Workspace.objects.filter(name="New workspace").aexists()
    sio_mock.emit.assert_not_called()


async def test_credentials_need_a_user_and_organization(service, runner, user):
    credential = create_env_credential(runner.organization, user)

    with pytest.raises(ConflictError, match="User and organization"):
        await service.workspace_provisioning.create_workspace(
            WorkspaceRequest(
                image_instance_id=create_image(runner, user).id,
                name="Missing context",
                attachments=Attachments(credential_ids=[credential.id]),
            )
        )


@pytest.mark.parametrize(
    "origin",
    [
        None,
        WorkspaceStatus.PENDING_DELETION,
        WorkspaceStatus.DELETING,
        WorkspaceStatus.DELETED,
    ],
)
@pytest.mark.parametrize("operation", ["create", "clone"])
async def test_captured_images_outlive_their_source_workspace(
    service, sio_mock, runner, user, origin, operation
):
    source = (
        create_workspace(runner=runner, created_by=user, status=origin)
        if origin
        else None
    )
    image = create_image(runner, user, origin_workspace=source)

    if operation == "create":
        workspace, task = await _create(service, runner, user, image.id)
    else:
        (
            workspace,
            task,
        ) = await service.workspace_provisioning.create_workspace_from_image_instance(
            image.id,
            name="Clone",
            user=user,
            organization_id=runner.organization_id,
        )

    assert (workspace.status, workspace.runner_id) == (
        WorkspaceStatus.CREATING,
        runner.id,
    )
    assert task.type == TaskType.CREATE_WORKSPACE_FROM_IMAGE_INSTANCE
    sio_mock.emit.assert_called_once()


async def test_clone_never_restores_credentials_from_the_source(
    service, sio_mock, runner, user
):
    source = create_workspace(runner=runner, created_by=user)
    source.credentials.add(create_env_credential(runner.organization, user))
    image = ImageInstance.objects.create(
        **capture_version_fields(runner, user),
        runner=runner,
        origin_workspace=source,
        created_by=user,
        name="Captured",
        runner_ref="captured",
        status=ImageInstance.Status.READY,
    )

    (
        workspace,
        _,
    ) = await service.workspace_provisioning.create_workspace_from_image_instance(
        image.id,
        name="Clone",
        user=user,
        organization_id=runner.organization_id,
    )

    assert workspace.credentials.count() == 0
    _, payload = sio_mock.emit.await_args.args[:2]
    assert payload["env_vars"] == {}
    assert payload["files"] == payload["ssh_keys"] == []


async def test_clone_with_missing_plugin_credentials_rolls_back_everything(
    service, sio_mock, runner, user
):
    from apps.credentials.models import (
        CredentialService,
        OrgCredentialServiceActivation,
    )
    from apps.plugins.models import (
        OrgPluginActivation,
        Plugin,
        PluginCredentialRequirement,
    )
    from apps.plugins.services.workspace_selection import PluginSelectionError

    organization = runner.organization
    required = CredentialService.objects.create(
        name="Required",
        slug="required-clone-credential",
        organization=organization,
        credential_type="env",
        env_var_name="CLONE_TOKEN",
    )
    OrgCredentialServiceActivation.objects.create(
        organization=organization, credential_service=required
    )
    plugin = Plugin.objects.create(
        name="Clone", slug="clone", organization=organization
    )
    OrgPluginActivation.objects.create(
        organization=organization, plugin=plugin, enabled_by=user
    )
    PluginCredentialRequirement.objects.create(
        plugin=plugin, key="token", credential_service=required, required=True
    )
    image = create_image(runner, user)
    before = (Workspace.objects.count(), Task.objects.count())

    with pytest.raises(PluginSelectionError):
        await service.workspace_provisioning.create_workspace_from_image_instance(
            image.id,
            name="Atomic clone",
            attachments=Attachments(credential_ids=[], plugin_ids=[plugin.id]),
            user=user,
            organization_id=runner.organization_id,
        )

    assert (Workspace.objects.count(), Task.objects.count()) == before
    sio_mock.emit.assert_not_called()
