"""Workspace reads: presence, auto-stop, image naming, selections and Windows licenses."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from typing_extensions import override

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.enums import RunnerStatus
from apps.runners.models.workspaces import Workspace
from apps.runners.services.workspace_reads import WorkspaceReadService
from common.guest_os import WINDOWS
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.runners.factories import (
    create_built_image,
    create_env_credential,
    create_image,
    create_workspace,
)

pytestmark = pytest.mark.django_db


class _Licenses(WindowsLicenseAdmission):
    """Answers a fixed license per asked workspace and records the questions."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[list[uuid.UUID]] = []

    @override
    def workspace_states_many(
        self, workspace_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, dict[str, str]]:
        self.asked.append(list(workspace_ids))
        return {
            workspace_id: {"kind": "kms", "activation_status": "activated"}
            for workspace_id in workspace_ids
        }


def test_presence_follows_the_runner_and_names_the_recipe(runner, user, workspace):
    reads = WorkspaceReadService()
    image = workspace.base_image_instance
    assert reads.summary(workspace) == {
        "runner_online": True,
        "base_image_name": image.name,
    }
    built = create_built_image(runner, user, name="Built image")
    assert built.origin_definition is not None
    workspace.base_image_instance = built
    workspace.save(update_fields=["base_image_instance"])
    runner.status = RunnerStatus.OFFLINE
    runner.save(update_fields=["status"])
    summary = reads.summary(Workspace.objects.get(id=workspace.id))
    assert summary == {
        "runner_online": False,
        "base_image_name": built.origin_definition.name,
    }


def test_running_workspaces_stop_after_the_organization_timeout(
    organization, workspace, stopped_workspace
):
    organization.workspace_auto_stop_timeout_minutes = 30
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    running, stopped = WorkspaceReadService().describe_many(
        [
            Workspace.objects.get(id=workspace.id),
            Workspace.objects.get(id=stopped_workspace.id),
        ]
    )
    assert running["auto_stop_timeout_minutes"] == 30
    assert running["auto_stop_at"] == workspace.last_activity_at + timedelta(minutes=30)
    assert stopped["auto_stop_at"] is None


def test_without_timeout_nothing_stops(organization, workspace):
    organization.workspace_auto_stop_timeout_minutes = None
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    described = WorkspaceReadService().describe(Workspace.objects.get(id=workspace.id))
    assert (described["auto_stop_timeout_minutes"], described["auto_stop_at"]) == (
        None,
        None,
    )


def test_details_carry_selections_versions_and_defaults(organization, user, workspace):
    credential = create_env_credential(organization, user)
    workspace.credentials.add(credential)
    described = WorkspaceReadService().describe(workspace)
    assert described["credential_ids"] == [credential.id]
    assert described["plugin_ids"] == []
    assert described["base_image"].id == workspace.base_image_instance_id
    assert described["pending_base_image"] is None
    assert described["guest_os"] == "linux"
    assert described["disk_usage"] is None
    assert (described["delete_last_error"], described["delete_attempt_count"]) == (
        "",
        0,
    )
    assert described["repos"] == []
    assert described["windows_license"] is None


def test_only_windows_workspaces_read_their_license(runner, user, workspace):
    windows = create_workspace(
        runner=runner,
        created_by=user,
        status=WorkspaceStatus.RUNNING,
        base_image_instance=create_image(runner, user, guest_os=WINDOWS),
    )
    licenses = _Licenses()
    reads = WorkspaceReadService(licenses=licenses)
    linux_view, windows_view = reads.describe_many([workspace, windows])
    assert licenses.asked == [[windows.id]]
    assert windows_view["guest_os"] == WINDOWS
    assert windows_view["windows_license"] == {
        "kind": "kms",
        "activation_status": "activated",
    }
    assert linux_view["windows_license"] is None


def test_an_empty_list_reads_nothing(django_assert_num_queries):
    licenses = _Licenses()
    with django_assert_num_queries(0):
        assert WorkspaceReadService(licenses=licenses).describe_many([]) == []
    assert licenses.asked == []
