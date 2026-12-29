"""Workspace payloads of the MCP tools: summaries, details, images and options."""

from __future__ import annotations

import uuid

import pytest

from apps.credentials.models import CredentialService
from apps.credentials.services.credentials import CredentialSvc
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.tools.workspace_views import (
    pick_image,
    workspace_details,
    workspace_options_view,
    workspace_plugin_state,
    workspace_summary,
)
from apps.plugins.models import Plugin, WorkspacePluginActivation
from apps.runners.enums import RunnerStatus
from apps.runners.models.images import ImageDefinition, ImageInstance
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing
from tests.apps.mcp_app.conftest import World, _build_world
from tests.apps.runners.factories import (
    create_built_image,
    create_env_credential,
    create_member,
    create_org,
    create_workspace,
    make_line,
)
from tests.apps.scheduled_tasks.launch_fixtures import make_task

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(db) -> World:
    return _build_world()


def offline_runner(world: World, name: str = "spare") -> Runner:
    return Runner.objects.create(
        organization=world.org,
        name=name,
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.OFFLINE,
    )


def create_other_workspace(world: World) -> uuid.UUID:
    return create_workspace(runner=world.runner, created_by=world.user, name="other").id


def owned(world: World) -> resolve.VisibleWorkspace:
    return resolve.workspace(world.ctx(), "billing-api", access=WorkspaceAccess.OWNER)


def shared_with_member(
    world: World, sharing: WorkspaceSharing
) -> tuple[ToolContext, resolve.VisibleWorkspace]:
    """Share the world's workspace and resolve it as another member sees it."""
    Workspace.objects.filter(id=world.workspace.id).update(sharing=sharing)
    ctx = world.ctx(user=create_member(world.org))
    return ctx, resolve.workspace(ctx, "billing-api", access=WorkspaceAccess.PREVIEWS)


# -- Summaries and details ------------------------------------------------


def test_summaries_show_state_and_drop_empty_fields(world):
    summary = workspace_summary(owned(world))
    assert summary["workspace_id"] == world.workspace.id
    assert (summary["name"], summary["status"], summary["runner_online"]) == (
        "billing-api",
        "running",
        True,
    )
    assert summary["agent_running"] is False
    assert "needs_intervention" not in summary
    assert "operation" not in summary


def test_summaries_name_the_owner_and_access_of_shared_workspaces(world):
    assert {"owner", "access"}.isdisjoint(workspace_summary(owned(world)))
    _ctx, workspace = shared_with_member(world, WorkspaceSharing.USE)

    summary = workspace_summary(workspace)

    assert (summary["owner"], summary["access"]) == (
        f"User {world.user.pk}",
        "use",
    )
    assert summary["name"] == "billing-api"


def test_details_hide_the_owners_selections_from_members(world):
    credential = create_env_credential(world.org, world.user, name="Deploy key")
    world.workspace.credentials.add(credential)
    plugin = Plugin.objects.create(owner=world.user, name="Mine", slug="mine")
    WorkspacePluginActivation.objects.create(workspace=world.workspace, plugin=plugin)
    ctx, workspace = shared_with_member(world, WorkspaceSharing.MANAGE)
    make_task(
        name="theirs",
        owner_id=ctx.user.id,
        workspace_id=world.workspace.id,
        organization_id=world.org.id,
    ).save()

    details = workspace_details(ctx, workspace)

    assert "credentials" not in details
    assert "plugins" not in details
    assert details["sharing"] == "manage"
    assert (details["owner"], details["access"]) == (f"User {world.user.pk}", "manage")
    assert details["total_chats"] == 0
    assert [task["name"] for task in details["scheduled_tasks"]] == ["theirs"]
    assert details["runner"] == {"runner_id": world.runner.id, "name": "local-qemu"}
    owners = workspace_details(world.ctx(), owned(world))
    assert [item["name"] for item in owners["credentials"]] == ["Deploy key"]
    assert owners["scheduled_tasks"] == []


def test_previews_members_see_no_chats_or_schedules(world):
    ctx, workspace = shared_with_member(world, WorkspaceSharing.PREVIEWS)

    details = workspace_details(ctx, workspace)

    assert {
        "credentials",
        "plugins",
        "recent_chats",
        "total_chats",
        "scheduled_tasks",
    }.isdisjoint(details)
    assert (details["sharing"], details["access"]) == ("previews", "previews")
    assert details["resources"]["vcpus"] == world.workspace.qemu_vcpus


def test_details_list_attachments_plugins_and_schedules(world):
    credential = create_env_credential(world.org, world.user, name="Deploy key")
    world.workspace.credentials.add(credential)
    plugin = Plugin.objects.create(owner=world.user, name="Mine", slug="mine")
    WorkspacePluginActivation.objects.create(workspace=world.workspace, plugin=plugin)
    for name, fields in (
        ("active", {}),
        ("ended", {"enabled": False, "recurrence": "once"}),
        ("paused", {"enabled": False}),
    ):
        make_task(
            name=name,
            owner_id=world.user.id,
            workspace_id=world.workspace.id,
            organization_id=world.org.id,
            **fields,
        ).save()
    make_task(
        name="elsewhere",
        owner_id=world.user.id,
        organization_id=world.org.id,
        workspace_id=create_other_workspace(world),
    ).save()

    details = workspace_details(world.ctx(), owned(world))

    assert details["credentials"] == [
        {"credential_id": credential.id, "name": "Deploy key", "type": "env"}
    ]
    assert details["plugins"] == [
        {"plugin_id": plugin.id, "name": "Mine", "enabled": True, "ready": True}
    ]
    schedules = {task["name"]: task for task in details["scheduled_tasks"]}
    assert set(schedules) == {"active", "ended", "paused"}
    assert schedules["active"]["status"] == "active"
    assert "next_run_at" in schedules["active"]
    assert schedules["ended"]["status"] == "ended"
    assert schedules["paused"] == {
        "scheduled_task_id": schedules["paused"]["scheduled_task_id"],
        "name": "paused",
        "status": "paused",
    }
    assert details["runner"] == {"runner_id": world.runner.id, "name": "local-qemu"}
    assert details["desktop"] == (
        f"{world.workspace.desktop_width}x{world.workspace.desktop_height}"
    )
    assert details["resources"]["vcpus"] == world.workspace.qemu_vcpus


def test_provider_secrets_are_never_listed_as_attachments(world):
    credential = create_env_credential(world.org, world.user, name="Model key")
    CredentialService.objects.filter(id=credential.service_id).update(
        credential_type="provider_secret"
    )
    world.workspace.credentials.add(credential)
    assert "credentials" not in workspace_details(world.ctx(), owned(world))


def test_plugin_states_name_missing_services_or_keys():
    state = workspace_plugin_state(
        {
            "workspace_enabled": True,
            "ready": False,
            "missing_required_credentials": [
                {"key": "gh", "service_name": "GitHub"},
                {"key": "npm", "service_name": ""},
            ],
        }
    )
    assert state == {
        "enabled": True,
        "ready": False,
        "missing_credentials": ["GitHub", "npm"],
    }


# -- Images ---------------------------------------------------------------


def test_without_ready_images_creation_explains_the_next_step(world):
    with pytest.raises(ToolError, match="No image is ready on an online runner"):
        pick_image(world.ctx(), None, None)


def test_a_single_image_is_picked_without_a_name(world):
    _, (version,) = make_line(world.runner, world.user, name="Ubuntu base")
    image, target = pick_image(world.ctx(), None, None)
    assert (image["name"], image["kind"], image["guest_os"]) == (
        "Ubuntu base",
        "captured",
        "linux",
    )
    assert target == {
        "runner_id": world.runner.id,
        "runner": "local-qemu",
        "image_instance_id": version.id,
    }


def test_several_images_need_a_name(world):
    make_line(world.runner, world.user, name="Ubuntu base")
    make_line(world.runner, world.user, name="Debian base")
    with pytest.raises(ToolError, match="Several images are available"):
        pick_image(world.ctx(), None, None)
    image, _ = pick_image(world.ctx(), "debian BASE", None)
    assert image["name"] == "Debian base"
    with pytest.raises(ToolError, match="workspace_options"):
        pick_image(world.ctx(), "Fedora", None)


def test_only_ready_versions_on_online_runners_are_offered(world):
    make_line(world.runner, world.user, versions=("building",), name="Busy")
    make_line(offline_runner(world), world.user, name="Offline")
    make_line(world.runner, world.user, name="Ready")
    options = workspace_options_view(world.ctx())
    assert [image["name"] for image in options["images"]] == ["Ready"]


def test_recipe_images_offer_each_active_build_on_an_online_runner(world):
    definition = ImageDefinition.objects.create(
        organization=world.org,
        created_by=world.user,
        name="Recipe",
        base_distro="ubuntu:24.04",
    )
    first = create_built_image(world.runner, world.user, definition=definition)
    second_runner = Runner.objects.create(
        organization=world.org,
        name="",
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    second = create_built_image(second_runner, world.user, definition=definition)
    create_built_image(offline_runner(world), world.user, definition=definition)
    failing_runner = Runner.objects.create(
        organization=world.org,
        name="failing",
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    create_built_image(
        failing_runner, world.user, definition=definition, build_status="failed"
    )
    image, target = pick_image(world.ctx(), "Recipe", str(second_runner.id))
    assert image["kind"] == "organization"
    assert {item["image_instance_id"] for item in image["targets"]} == {
        first.id,
        second.id,
    }
    assert target["runner"] == str(second_runner.id)[:8]
    ImageDefinition.objects.filter(id=definition.id).update(status="deactivated")
    with pytest.raises(ToolError, match="No image is ready"):
        pick_image(world.ctx(), "Recipe", None)


def test_windows_images_report_their_minimums(world):
    _, (windows,) = make_line(world.runner, world.user, name="Windows base")
    ImageInstance.objects.filter(pk=windows.pk).update(
        guest_os="windows", min_disk_size_gb=90
    )
    (image,) = workspace_options_view(world.ctx())["images"]
    assert image["guest_os"] == "windows"
    assert image["minimums"] == {"vcpus": 2, "memory_mb": 4096, "disk_gb": 90}
    assert image["runners"] == ["local-qemu"]
    assert "targets" not in image


# -- Options --------------------------------------------------------------


def test_options_list_runners_credentials_and_available_plugins(world):
    spare = offline_runner(world, name="")
    credential = create_env_credential(world.org, world.user, name="Shared key")
    personal_service = CredentialService.objects.get(id=credential.service_id)
    personal = CredentialSvc().create_personal_credential(
        service_id=personal_service.id,
        name="My key",
        value="v",
        user=world.user,
        org_id=world.org.id,
    )
    Plugin.objects.create(
        owner=world.user, name="Mine", slug="mine", description="Mine."
    )
    Plugin.objects.create(organization=world.org, name="Unreleased", slug="unreleased")

    options = workspace_options_view(world.ctx())

    runners = {runner["runner_id"]: runner for runner in options["runners"]}
    assert runners[world.runner.id]["online"] is True
    assert runners[spare.id] == {
        "runner_id": spare.id,
        "name": str(spare.id)[:8],
        "online": False,
        "defaults": {
            "vcpus": spare.qemu_default_vcpus,
            "memory_mb": spare.qemu_default_memory_mb,
            "disk_gb": spare.qemu_default_disk_size_gb,
        },
        "limits": {
            "vcpus": [spare.qemu_min_vcpus, spare.qemu_max_vcpus],
            "memory_mb": [spare.qemu_min_memory_mb, spare.qemu_max_memory_mb],
            "disk_gb": [spare.qemu_min_disk_size_gb, spare.qemu_max_disk_size_gb],
        },
    }
    scopes = {item["name"]: item["scope"] for item in options["credentials"]}
    assert scopes == {"Shared key": "organization", "My key": "personal"}
    assert personal.id in {item["credential_id"] for item in options["credentials"]}
    names = [plugin["name"] for plugin in options["plugins"]]
    assert "Mine" in names
    assert "Unreleased" not in names


def test_admins_see_only_plugins_new_workspaces_can_use(world):
    Plugin.objects.create(organization=world.org, name="Unreleased", slug="unreleased")
    options = workspace_options_view(world.ctx(role="admin"))
    assert "Unreleased" not in [plugin["name"] for plugin in options["plugins"]]


def test_instance_runners_and_their_global_images_are_offered(world):
    instance_runner = Runner.objects.create(
        name="shared",
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
        sid="shared-sid",
    )
    recipe = ImageDefinition.objects.create(name="Global base")
    create_built_image(instance_runner, definition=recipe)
    stranger = create_member(create_org())
    make_line(instance_runner, stranger, name="Not ours", organization=create_org())

    options = workspace_options_view(world.ctx())

    assert instance_runner.id in {runner["runner_id"] for runner in options["runners"]}
    assert [image["name"] for image in options["images"]] == ["Global base"]
