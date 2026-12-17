"""MCP app tools: publishing an Expo build to the user's phone and listing apps."""

from __future__ import annotations

from dataclasses import replace

import pytest
from asgiref.sync import sync_to_async

from apps.mobile_apps.services import published_apps as services
from apps.mobile_apps.services.export import ExportError
from apps.runners.exceptions import RunnerOfflineError
from tests.apps.accounts.factories import create_user
from tests.apps.mcp_app.conftest import fails, ok, principal_of, public_ok
from tests.apps.mobile_apps.conftest import FakeReader, build_files

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def media_root(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"


def use_reader(monkeypatch, reader) -> None:
    """Serve builds from *reader* instead of a workspace VM."""
    monkeypatch.setattr(services, "WorkspaceExportReader", lambda: reader)


async def test_publish_then_update_and_list(world, monkeypatch):
    files, package = build_files(
        dependencies={"expo": "~57.0.30", "expo-camera": "~58.0.0"}
    )
    reader = FakeReader(files, package)
    use_reader(monkeypatch, reader)
    ctx = world.ctx()

    first = await ok(ctx, "app_publish", project_path="/workspace/todo", notes="v1")
    assert first["name"] == "Todo"
    assert first["version"] == 1
    assert first["version_name"] == "1.0.0"
    assert first["platforms"] == ["android", "ios"]
    assert "install it from Apps" in first["next"]
    assert any("expo-camera" in warning for warning in first["warnings"])
    assert reader.calls == [(world.workspace.id, "/workspace/todo", "dist")]

    second = await ok(
        ctx, "app_publish", project_path="/workspace/todo", output_dir="build"
    )
    assert second["app_id"] == first["app_id"]
    assert second["version"] == 2
    assert "update" in second["next"]
    assert reader.calls[-1][2] == "build"

    listed = await ok(ctx, "app_list")
    assert listed["total"] == 1
    app = listed["apps"][0]
    assert app["slug"] == "todo"
    assert app["version"] == 2
    assert app["project_path"] == "/workspace/todo"
    assert app["workspace"] == "billing-api"
    assert listed["runtime"]["expo_sdk"].startswith("57")


async def test_build_problems_reach_the_agent(world, monkeypatch):
    class Failing:
        async def read(self, *args):
            raise ExportError("No dist/metadata.json found. Build the app first.")

    use_reader(monkeypatch, Failing())
    error = await fails(world.ctx(), "app_publish", project_path="todo")
    assert "Build the app first" in error


async def test_offline_runner_is_reported(world, monkeypatch):
    class Offline:
        async def read(self, *args):
            raise RunnerOfflineError("runner-1")

    use_reader(monkeypatch, Offline())
    error = await fails(world.ctx(), "app_publish", project_path="todo")
    assert "Could not read the build from the workspace" in error


async def test_apps_are_private_to_their_owner(world, monkeypatch):
    from asgiref.sync import sync_to_async

    from apps.organizations.models import Membership, MembershipRole

    files, package = build_files()
    use_reader(monkeypatch, FakeReader(files, package))
    await ok(world.ctx(), "app_publish", project_path="/workspace/todo")

    def stranger():
        user = create_user("stranger-apps@example.com")
        Membership.objects.create(
            user=user, organization=world.org, role=MembershipRole.MEMBER
        )
        return user

    other = await sync_to_async(stranger)()
    listed = await ok(world.ctx(user=other), "app_list")
    assert listed["apps"] == []
    assert listed["total"] == 0


@pytest.mark.django_db
def test_publish_description_names_only_modules_the_runtime_lacks():
    """Agents pick modules from the description; it must match runtime.json."""
    from apps.mcp_app.tools.apps import TOOLS
    from apps.mobile_apps.runtime import app_runtime

    description = next(spec for spec in TOOLS if spec.name == "app_publish").description
    excluded = description.split("except ", 1)[1].split(";", 1)[0]
    names = [name.strip() for name in excluded.replace(" and ", ", ").split(",")]

    assert "expo-sqlite" in names
    assert "expo-image" in names
    packages = app_runtime().packages
    assert [
        name for name in names if name.startswith("expo-") and name in packages
    ] == []


async def test_clients_outside_opencuria_name_the_workspace(world, monkeypatch):
    files, package = build_files()
    reader = FakeReader(files, package)
    use_reader(monkeypatch, reader)
    principal = await sync_to_async(principal_of)(world)

    published = await public_ok(
        principal,
        "app_publish",
        workspace="billing-api",
        project_path="/workspace/todo",
    )
    # The in-process contract has no workspace: the handler still refuses.
    missing = await fails(
        replace(world.ctx(), workspace_id=None),
        "app_publish",
        project_path="/workspace/todo",
    )

    assert published["version"] == 1
    assert reader.calls == [(world.workspace.id, "/workspace/todo", "dist")]
    assert "Pass workspace" in missing
