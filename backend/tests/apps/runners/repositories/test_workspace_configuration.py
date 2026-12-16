"""Workspace configuration transactions and the relations workspace reads load."""

from __future__ import annotations

import uuid

import pytest
from django.db import transaction

from apps.runners.models.images import ImageInstance
from apps.runners.models.workspaces import Workspace, WorkspaceProcess
from apps.runners.repositories import workspace_configuration
from apps.runners.repositories.workspace_configuration import (
    WorkspaceConfigurationRepository,
    WorkspaceReadRepository,
)
from apps.runners.repositories.workspaces import NewWorkspace
from common.exceptions import ConflictError, NotFoundError
from tests.apps.runners.factories import (
    create_env_credential,
    create_image,
    create_workspace,
    owner_of,
)

pytestmark = pytest.mark.django_db


def test_creation_hands_out_only_a_ready_selection(runner, user):
    image = create_image(runner, user)
    with WorkspaceConfigurationRepository.creating(runner.id, image.id) as selected:
        assert selected.id == image.id
        assert transaction.get_connection().in_atomic_block
    ImageInstance.objects.filter(id=image.id).update(status="failed")
    with (
        pytest.raises(ConflictError, match="no longer ready"),
        WorkspaceConfigurationRepository.creating(runner.id, image.id),
    ):
        pass


def test_updates_reread_the_workspace_after_taking_the_runner_lock(
    workspace, monkeypatch
):
    real_lock = workspace_configuration.lock_runner

    def renamed_while_waiting(runner_id: uuid.UUID) -> None:
        Workspace.objects.filter(id=workspace.id).update(name="Renamed elsewhere")
        real_lock(runner_id)

    monkeypatch.setattr(workspace_configuration, "lock_runner", renamed_while_waiting)
    with WorkspaceConfigurationRepository.updating(workspace.id) as locked:
        assert locked.name == "Renamed elsewhere"
        assert transaction.get_connection().in_atomic_block


def test_a_workspace_deleted_before_or_while_locking_is_not_found(
    workspace, monkeypatch
):
    with (
        pytest.raises(NotFoundError, match="Workspace"),
        WorkspaceConfigurationRepository.updating(uuid.uuid4()),
    ):
        pass
    monkeypatch.setattr(
        workspace_configuration,
        "lock_runner",
        lambda _runner_id: Workspace.objects.filter(id=workspace.id).delete(),
    )
    with (
        pytest.raises(NotFoundError, match=str(workspace.id)),
        WorkspaceConfigurationRepository.updating(workspace.id),
    ):
        pass


def _new(runner, user, image, name="Created") -> NewWorkspace:
    return NewWorkspace(
        workspace_id=uuid.uuid4(),
        runner=runner,
        organization_id=owner_of(runner).id,
        name=name,
        base_image_instance=image,
        qemu_vcpus=2,
        qemu_memory_mb=2048,
        qemu_disk_size_gb=20,
        created_by=user,
    )


def test_a_new_workspace_restores_the_image_processes_and_credentials(
    runner, user, organization
):
    image = create_image(
        runner,
        user,
        process_definitions=[{"name": "web", "command": "npm start", "workdir": "/w"}],
    )
    credential = create_env_credential(organization, user)
    workspace = WorkspaceConfigurationRepository.initialize(
        _new(runner, user, image), credentials=[credential], credentials_present=True
    )
    (process,) = WorkspaceProcess.objects.filter(workspace=workspace)
    assert (process.name, process.command, process.kind, process.run_count) == (
        "web",
        "npm start",
        "persistent",
        0,
    )
    assert process.created_by_id == user.id
    assert list(workspace.credentials.all()) == [credential]
    assert workspace.credentials_present


def test_credentials_present_stays_false_until_delivered(runner, user):
    workspace = WorkspaceConfigurationRepository.initialize(
        _new(runner, user, create_image(runner, user)),
        credentials=[],
        credentials_present=False,
    )
    assert not Workspace.objects.get(id=workspace.id).credentials_present


def test_reads_resolve_runner_organization_and_image_names(organization, workspace):
    organization.workspace_auto_stop_timeout_minutes = 45
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    pending = create_image(workspace.runner, None, name="Next")
    workspace.pending_base_image_instance = pending
    workspace.save(update_fields=["pending_base_image_instance"])
    fresh = Workspace.objects.get(id=workspace.id)

    related = WorkspaceReadRepository.load_relations_many([fresh])[fresh.id]

    assert related.runner_status == "online"
    assert related.auto_stop_timeout_minutes == 45
    assert related.base_image == workspace.base_image_instance
    assert related.pending_base_image == pending
    assert related.base_image_definition_name is None
    compact = WorkspaceReadRepository.load_relations(fresh, include_pending_image=False)
    assert compact.pending_base_image is None


def test_a_list_read_prefetches_instead_of_querying_per_workspace(
    runner, user, django_assert_max_num_queries
):
    for name in ("a", "b", "c"):
        create_workspace(runner=runner, created_by=user, name=name)
    workspaces = list(Workspace.objects.filter(runner=runner))
    with django_assert_max_num_queries(4):
        related = WorkspaceReadRepository.load_relations_many(workspaces)
    assert {facts.runner_status for facts in related.values()} == {"online"}
