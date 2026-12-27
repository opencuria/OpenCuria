"""Workspace reads: presence, auto-stop, image naming, selections, licenses, access."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from django.utils import timezone
from typing_extensions import override

from apps.licensing.services.admission import WindowsLicenseAdmission
from apps.runners.domain.runner_presence import RESUMING_CAPABILITIES
from apps.runners.enums import RunnerStatus
from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.models.workspaces import Workspace
from apps.runners.services.workspace_reads import WorkspaceReadService
from common.guest_os import WINDOWS
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.runners.factories import (
    create_built_image,
    create_env_credential,
    create_image,
    create_user,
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


def test_a_runner_that_is_away_for_a_moment_still_counts_as_online(
    runner, workspace, settings
):
    """Clients offer the chat meanwhile: the server keeps messages for it."""
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300
    reads = WorkspaceReadService()

    def shown_after(seconds: int, capabilities: list[str]) -> bool:
        runner.status = RunnerStatus.OFFLINE
        runner.capabilities = capabilities
        runner.disconnected_at = timezone.now() - timedelta(seconds=seconds)
        runner.save()
        current = Workspace.objects.get(id=workspace.id)
        return reads.summary(current)["runner_online"]

    resuming = sorted(RESUMING_CAPABILITIES)
    assert shown_after(30, resuming) is True
    assert shown_after(301, resuming) is False
    # Before 1.0 a runner's work ends with its connection.
    assert shown_after(30, []) is False


def test_running_workspaces_stop_after_the_organization_timeout(
    organization, workspace, stopped_workspace
):
    organization.workspace_auto_stop_timeout_minutes = 30
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    running, stopped = WorkspaceReadService().describe_many(
        [
            Workspace.objects.get(id=workspace.id),
            Workspace.objects.get(id=stopped_workspace.id),
        ],
        viewer_id=workspace.created_by_id,
    )
    assert running["auto_stop_timeout_minutes"] == 30
    assert running["auto_stop_at"] == workspace.last_activity_at + timedelta(minutes=30)
    assert stopped["auto_stop_at"] is None


def test_without_timeout_nothing_stops(organization, workspace):
    organization.workspace_auto_stop_timeout_minutes = None
    organization.save(update_fields=["workspace_auto_stop_timeout_minutes"])
    described = WorkspaceReadService().describe(
        Workspace.objects.get(id=workspace.id), viewer_id=workspace.created_by_id
    )
    assert (described["auto_stop_timeout_minutes"], described["auto_stop_at"]) == (
        None,
        None,
    )


def test_details_carry_selections_versions_and_defaults(organization, user, workspace):
    credential = create_env_credential(organization, user)
    workspace.credentials.add(credential)
    described = WorkspaceReadService().describe(workspace, viewer_id=user.id)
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
    assert "repos" not in described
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
    linux_view, windows_view = reads.describe_many(
        [workspace, windows], viewer_id=user.id
    )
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
        assert (
            WorkspaceReadService(licenses=licenses).describe_many([], viewer_id=1) == []
        )
    assert licenses.asked == []


def test_the_owner_reads_their_sharing_access_and_label(organization, user, workspace):
    user.first_name, user.last_name = "Ada", "Lovelace"
    user.save(update_fields=["first_name", "last_name"])
    workspace.credentials.add(create_env_credential(organization, user))

    described = WorkspaceReadService().describe(
        Workspace.objects.get(id=workspace.id), viewer_id=user.id
    )

    assert described["sharing"] == WorkspaceSharing.PRIVATE
    assert described["access"] == WorkspaceAccess.OWNER
    assert described["owner_label"] == "Ada Lovelace"
    assert len(described["credential_ids"]) == 1


@pytest.mark.parametrize(
    ("sharing", "access"),
    [
        (WorkspaceSharing.PREVIEWS, WorkspaceAccess.PREVIEWS),
        (WorkspaceSharing.USE, WorkspaceAccess.USE),
        (WorkspaceSharing.MANAGE, WorkspaceAccess.MANAGE),
    ],
)
def test_members_never_read_the_owners_selections_or_license(
    runner, organization, user, sharing, access
):
    """Credentials, plugins and licenses are the owner's; members see the access."""
    windows = create_workspace(
        runner=runner,
        created_by=user,
        status=WorkspaceStatus.RUNNING,
        base_image_instance=create_image(runner, user, guest_os=WINDOWS),
        sharing=sharing,
    )
    windows.credentials.add(create_env_credential(organization, user))
    member = create_user("member")

    [described] = WorkspaceReadService(licenses=_Licenses()).describe_many(
        [Workspace.objects.get(id=windows.id)], viewer_id=member.id
    )

    assert described["access"] == access
    assert described["sharing"] == sharing
    assert described["owner_label"] == f"User {user.pk}"
    assert (described["credential_ids"], described["plugin_ids"]) == ([], [])
    assert described["windows_license"] is None


def test_describing_a_private_workspace_to_another_user_is_refused(workspace):
    """Callers authorize first; a slip never leaks the workspace."""
    with pytest.raises(WorkspaceNotFoundError):
        WorkspaceReadService().describe(workspace, viewer_id=create_user().id)
