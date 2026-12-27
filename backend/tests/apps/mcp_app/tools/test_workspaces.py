"""Workspace tools."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.credentials.models import CredentialService, OrgCredentialServiceActivation
from apps.credentials.services.credentials import CredentialSvc
from apps.mcp_app.server import approval_reason
from apps.mcp_app.tools import workspaces as workspaces_tools
from apps.runners.models.images import (
    ImageInstance,
)
from apps.runners.models.workspaces import Workspace
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.workspace_lifecycle import (
    WorkspaceLifecycleService,
)
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceSharing
from tests.apps.mcp_app.conftest import fails, ok, tools_of
from tests.apps.runners.factories import create_member, make_line

pytestmark = pytest.mark.django_db(transaction=True)

served = tools_of(workspaces_tools)


def _token_service(world):
    return CredentialService.objects.create(
        organization=world.org,
        name="Acme token",
        slug=f"acme-token-{uuid.uuid4().hex[:6]}",
        credential_type="env",
        env_var_name="ACME_TOKEN",
    )


async def test_workspace_list_get_and_rename(world):
    ctx = world.ctx()

    listed = await ok(ctx, "workspace_list", status="running")
    detail = await ok(ctx, "workspace_get", workspace="BILLING-API")
    renamed = await ok(ctx, "workspace_update", workspace="billing-api", name="billing")

    assert listed["workspaces"][0]["name"] == "billing-api"
    assert listed["workspaces"][0]["runner_online"] is True
    assert detail["runner"]["name"] == "local-qemu"
    assert detail["recent_chats"] == []
    assert detail["total_chats"] == 0
    assert renamed["name"] == "billing"
    assert renamed["updated_fields"] == ["name"]
    assert "Pass at least one field" in await fails(
        ctx, "workspace_update", workspace="billing"
    )


async def test_power_tools_are_idempotent_and_delete_dispatches(world, monkeypatch):
    calls = []

    async def remove(self, workspace_id):
        calls.append(("remove", workspace_id))

    async def stop(self, workspace_id, **kwargs):
        calls.append(("stop", workspace_id))

    monkeypatch.setattr(WorkspaceLifecycleService, "remove_workspace", remove)
    monkeypatch.setattr(WorkspaceLifecycleService, "stop_workspace", stop)
    ctx = world.ctx()

    started = await ok(ctx, "workspace_start", workspace="billing-api")
    assert started["status"] == "running"
    assert "chats can be started" in started["next_step"]

    await ok(ctx, "workspace_stop", workspace="billing-api")
    world.workspace.status = WorkspaceStatus.STOPPED
    await sync_to_async(world.workspace.save)()
    await ok(ctx, "workspace_stop", workspace="billing-api")  # already stopped

    deleted = await ok(ctx, "workspace_delete", workspace="billing-api")
    assert deleted["deleted"] is True
    assert calls == [("stop", world.workspace.id), ("remove", world.workspace.id)]


async def test_a_wait_for_a_workspace_ends_with_the_server(world, monkeypatch):
    await sync_to_async(Workspace.objects.filter(id=world.workspace.id).update)(
        status=WorkspaceStatus.CREATING
    )
    monkeypatch.setattr(workspaces_tools, "server_end", SimpleNamespace(has_begun=True))

    async with asyncio.timeout(10):
        waited = await ok(
            world.ctx(), "workspace_start", workspace="billing-api", wait_seconds=60
        )

    assert waited["status"] == "creating"
    assert "workspace_get" in waited["next_step"]


async def test_workspace_create_without_ready_image_explains_next_step(world):
    error = await fails(world.ctx(), "workspace_create", name="new-one")

    assert "No image is ready" in error


async def test_workspace_create_clones_no_repositories(world):
    """Agents clone repositories themselves once the workspace runs."""
    error = await fails(
        world.ctx(),
        "workspace_create",
        name="new-one",
        repos=["https://github.com/acme/api.git"],
    )

    assert "repos" in error
    assert not await Workspace.objects.filter(name="new-one").aexists()


def _selected_token(world, value: str):
    service = _token_service(world)
    OrgCredentialServiceActivation.objects.create(
        organization=world.org, credential_service=service
    )
    return CredentialSvc().create_personal_credential(
        service_id=service.id,
        name="Acme credential",
        value=value,
        user=world.user,
        org_id=world.org.id,
    )


async def test_workspace_create_attaches_credentials_by_name(world, monkeypatch):
    emit = AsyncMock()
    monkeypatch.setattr(get_runner_service().runner_transport, "emit_to_runner", emit)
    credential = await sync_to_async(_selected_token)(world, "create-secret")
    await sync_to_async(make_line)(world.runner, world.user, name="Captured base")

    created = await ok(
        world.ctx(),
        "workspace_create",
        name="with-credentials",
        credentials=["Acme credential"],
    )

    workspace = await sync_to_async(Workspace.objects.get)(pk=created["workspace_id"])
    attached = await sync_to_async(list)(
        workspace.credentials.values_list("id", flat=True)
    )
    assert attached == [credential.id]
    assert "create-secret" not in json.dumps(created, default=str)
    assert emit.await_args is not None
    payload = next(arg for arg in emit.await_args.args if isinstance(arg, dict))
    assert payload["env_vars"] == {"ACME_TOKEN": "create-secret"}


async def test_workspace_update_replaces_credentials_by_name(world, monkeypatch):
    async def acknowledge(_event, payload, **_kwargs):
        return {"ok": True, "credentials_present": bool(payload["env_vars"])}

    transport = AsyncMock()
    transport.call.side_effect = acknowledge
    world.runner.sid = "mcp-credential-runner"
    await sync_to_async(world.runner.save)(update_fields=["sid"])
    monkeypatch.setattr(get_runner_service().runner_transport, "sio", transport)
    credential = await sync_to_async(_selected_token)(world, "update-secret")
    ctx = world.ctx()

    attached = await ok(
        ctx, "workspace_update", workspace="billing-api", credentials=[credential.name]
    )
    detached = await ok(
        ctx, "workspace_update", workspace="billing-api", credentials=[]
    )

    assert [c["name"] for c in attached["credentials"]] == ["Acme credential"]
    assert "credentials" not in detached
    injected = [
        next(arg for arg in call.args if isinstance(arg, dict))["env_vars"]
        for call in transport.call.await_args_list
    ]
    assert injected == [{"ACME_TOKEN": "update-secret"}, {}]


async def test_workspace_options_and_create_report_the_guest_os(world, monkeypatch):
    monkeypatch.setattr(
        get_runner_service().runner_transport, "emit_to_runner", AsyncMock()
    )

    def captured_lines() -> None:
        make_line(world.runner, world.user, name="Ubuntu base")
        _, (windows,) = make_line(world.runner, world.user, name="Windows base")
        ImageInstance.objects.filter(pk=windows.pk).update(
            guest_os="windows", min_disk_size_gb=80
        )
        from apps.licensing.models import WindowsLicensePolicy

        WindowsLicensePolicy.objects.update_or_create(
            organization_id=world.org.id,
            defaults={"mode": "unlicensed"},
        )

    await sync_to_async(captured_lines)()
    ctx = world.ctx()

    options = await ok(ctx, "workspace_options")
    created = await ok(ctx, "workspace_create", name="win", image="Windows base")

    images = {image["name"]: image for image in options["images"]}
    assert images["Ubuntu base"]["guest_os"] == "linux"
    assert "minimums" not in images["Ubuntu base"]
    assert images["Windows base"]["guest_os"] == "windows"
    assert images["Windows base"]["minimums"] == {
        "vcpus": 2,
        "memory_mb": 4096,
        "disk_gb": 80,
    }
    assert created["guest_os"] == "windows"
    workspace = await sync_to_async(Workspace.objects.get)(pk=created["workspace_id"])
    assert workspace.qemu_disk_size_gb == 80
    detail = await ok(ctx, "workspace_get", workspace=str(workspace.id))
    assert detail["image"]["guest_os"] == "windows"
    assert detail["resources"] == {"vcpus": 2, "memory_mb": 4096, "disk_gb": 80}
    too_small = await fails(
        ctx, "workspace_create", name="small", image="Windows base", memory_mb=2048
    )
    assert "Windows workspaces need at least 4096 MiB RAM" in too_small


def _colleague(world) -> User:
    """Another member of the world's organization."""
    return create_member(world.org)


async def _share(world, sharing: WorkspaceSharing) -> None:
    await sync_to_async(Workspace.objects.filter(id=world.workspace.id).update)(
        sharing=sharing
    )


async def test_sharing_a_workspace_needs_approval_and_reaches_members(world):
    ctx = world.ctx()

    async def reason(**arguments: Any) -> str | None:
        return await approval_reason(ctx, "workspace_update", arguments)

    assert await reason(workspace="billing-api", sharing="use") == (
        "share workspace 'billing-api' with every member of the organization "
        "(its chats, Git, desktop, terminal and files)"
    )
    assert await reason(workspace="billing-api", sharing="manage") == (
        "share workspace 'billing-api' with every member of the organization "
        "(everything but sharing, credentials and plugins)"
    )
    assert await reason(workspace="billing-api", sharing="private") is None

    shared = await ok(ctx, "workspace_update", workspace="billing-api", sharing="use")

    assert (shared["sharing"], shared["updated_fields"]) == ("use", ["sharing"])
    stored = await sync_to_async(Workspace.objects.get)(pk=world.workspace.id)
    assert stored.sharing == WorkspaceSharing.USE
    member = await sync_to_async(_colleague)(world)
    listed = await ok(world.ctx(user=member), "workspace_list")
    (entry,) = listed["workspaces"]
    assert (entry["name"], entry["access"]) == ("billing-api", "use")
    assert entry["owner"] == f"User {world.user.pk}"


async def test_sharing_and_new_credentials_are_approved_together(world):
    await sync_to_async(_selected_token)(world, "secret")

    assert await approval_reason(
        world.ctx(),
        "workspace_update",
        {
            "workspace": "billing-api",
            "credentials": ["Acme credential"],
            "sharing": "previews",
        },
    ) == (
        "attach credentials 'Acme credential' to workspace 'billing-api' and "
        "share workspace 'billing-api' with every member of the organization "
        "(its previews)"
    )


async def test_managers_edit_but_never_share_a_shared_workspace(world):
    await _share(world, WorkspaceSharing.MANAGE)
    member = world.ctx(user=await sync_to_async(_colleague)(world))

    renamed = await ok(member, "workspace_update", workspace="billing-api", name="api")
    refused = await fails(
        member, "workspace_update", workspace="api", sharing="private"
    )

    assert renamed["name"] == "api"
    assert "Only the workspace owner can change its sharing" in refused
    stored = await sync_to_async(Workspace.objects.get)(pk=world.workspace.id)
    assert stored.sharing == WorkspaceSharing.MANAGE


async def test_members_who_use_a_workspace_neither_start_nor_edit_it(
    world, monkeypatch
):
    stop = AsyncMock()
    monkeypatch.setattr(WorkspaceLifecycleService, "stop_workspace", stop)
    await _share(world, WorkspaceSharing.USE)
    member = world.ctx(user=await sync_to_async(_colleague)(world))

    detail = await ok(member, "workspace_get", workspace="billing-api")
    for tool, extra in (
        ("workspace_stop", {}),
        ("workspace_delete", {}),
        ("workspace_update", {"name": "x"}),
    ):
        error = await fails(member, tool, workspace="billing-api", **extra)
        assert "this needs management (start, stop, edit and delete)" in error

    assert (detail["access"], detail["sharing"]) == ("use", "use")
    assert stop.await_count == 0
