"""Workspace payloads of the MCP tools: summaries, details, images and options."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

from apps.credentials.services.credentials import CredentialSvc
from apps.harness.sessions.conversations import ConversationService
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.results import compact, timestamp
from apps.plugins.services.plugins import PluginService
from apps.plugins.services.workspace_selection import WorkspacePluginService
from apps.runners.domain.guest_os import distro_guest_os, image_minimums
from apps.runners.enums import RunnerStatus
from apps.runners.services.composition import get_runner_service
from apps.runners.services.image_definitions import ImageDefinitionService
from apps.runners.services.image_versions import ImageVersionService
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.guest_os import WINDOWS, normalize_guest_os
from common.workspace_sharing import WorkspaceAccess

#: Image recipe states hidden from new workspaces (mirrors the webapp).
_HIDDEN_DEFINITION_STATUSES = frozenset(
    {"deleted", "pending_deletion", "deleting", "delete_failed", "deactivated"}
)


def workspace_summary(workspace: resolve.VisibleWorkspace) -> dict[str, Any]:
    """Return the compact list entry for a workspace."""
    summary = workspace.summary()
    shared = workspace.access != WorkspaceAccess.OWNER
    return compact(
        {
            "workspace_id": workspace.id,
            "name": workspace.name,
            "status": workspace.status,
            "operation": workspace.active_operation,
            "agent_running": workspace.agent_running,
            "runner_online": summary["runner_online"],
            "image": summary["base_image_name"],
            "needs_intervention": workspace.needs_intervention or None,
            "last_activity_at": workspace.last_activity_at,
            "created_at": workspace.created_at,
            "owner": workspace.owner if shared else None,
            "access": workspace.access.value if shared else None,
        }
    )


def _record_details(ctx: ToolContext, workspace_id: uuid.UUID) -> dict[str, Any]:
    """Return the runner, image, resources and desktop of a workspace."""
    record = get_runner_service().workspace_access.get_workspace_for_user(
        workspace_id,
        user=ctx.user,
        organization_id=ctx.organization_id,
        access=WorkspaceAccess.PREVIEWS,
    )
    runner = record.runner
    ref = ImageVersionService().version_ref(record.base_image_instance)
    image = None
    if ref is not None:
        image = compact(
            {
                "name": ref.name,
                "version": ref.version,
                "guest_os": record.guest_os,
                "update_available": ref.update_available or None,
            }
        )
    return {
        "lifecycle_diagnostic": record.lifecycle_diagnostic or None,
        "runner": compact({"runner_id": runner.id, "name": runner.name or None}),
        "image": image,
        "resources": compact(
            {
                "vcpus": record.qemu_vcpus,
                "memory_mb": record.qemu_memory_mb,
                "disk_gb": record.qemu_disk_size_gb,
            }
        ),
        "desktop": f"{record.desktop_width}x{record.desktop_height}",
        "created_at": record.created_at,
    }


def workspace_plugin_state(plugin: Mapping[str, Any]) -> dict[str, Any]:
    """Return a plugin's state in a workspace: enabled, ready, missing credentials."""
    return {
        "enabled": plugin["workspace_enabled"],
        "ready": plugin["ready"],
        "missing_credentials": [
            gap.get("service_name") or gap.get("key")
            for gap in plugin["missing_required_credentials"]
        ],
    }


def workspace_details(
    ctx: ToolContext, workspace: resolve.VisibleWorkspace
) -> dict[str, Any]:
    """Return the full workspace view with attachments, chats and schedules.

    Credentials and plugins are the owner's; chats need the use of it.
    """
    data = workspace_summary(workspace)
    data.update(compact(_record_details(ctx, workspace.id)))
    data["sharing"] = workspace.sharing
    if workspace.access == WorkspaceAccess.OWNER:
        data.update(_owner_selections(ctx, workspace))
    if workspace.access.allows(WorkspaceAccess.USE):
        data.update(_chats_and_schedules(ctx, workspace))
    return data


def _owner_selections(
    ctx: ToolContext, workspace: resolve.VisibleWorkspace
) -> dict[str, Any]:
    """Return the credentials and plugins the owner chose for the workspace."""
    credentials = [
        {
            "credential_id": credential.id,
            "name": credential.name,
            "type": credential.service.credential_type,
        }
        for credential in CredentialSvc().list_workspace_credentials(workspace.id)
        if credential.service.credential_type != "provider_secret"
    ]
    plugins = [
        compact(
            {
                "plugin_id": plugin["id"],
                "name": plugin["name"],
                **workspace_plugin_state(plugin),
            }
        )
        for plugin in WorkspacePluginService().list_workspace_plugins(
            workspace=workspace.record, org_id=ctx.organization_id
        )
    ]
    return {**compact({"credentials": credentials}), "plugins": plugins}


def _chats_and_schedules(
    ctx: ToolContext, workspace: resolve.VisibleWorkspace
) -> dict[str, Any]:
    """Return the workspace's recent chats and the caller's schedules in it."""
    chats = ConversationService().list_conversations(workspace_ids=[workspace.id])
    recent = [
        compact(
            {
                "chat_id": chat["session_id"],
                "title": chat["title"],
                "status": "running" if chat["status"] == "busy" else "idle",
                "waiting_for_input": chat["needs_attention"] or None,
                "last_message_at": timestamp(chat["last_message_at"]),
            }
        )
        for chat in chats[:5]
    ]
    schedules = [
        compact(
            {
                "scheduled_task_id": task.id,
                "name": task.name,
                "status": "active"
                if task.enabled
                else "ended"
                if task.recurrence == "once"
                else "paused",
                "next_run_at": task.next_run_at if task.enabled else None,
            }
        )
        for task in ScheduledTaskService().list(
            organization_id=ctx.organization_id, owner_id=ctx.user.id
        )
        if task.workspace_id == workspace.id
    ]
    return {
        "recent_chats": recent,
        "total_chats": len(chats),
        "scheduled_tasks": schedules,
    }


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def _guest_facts(
    guest_os: str | None, min_disk_gb: int | None = None
) -> dict[str, Any]:
    """Return the guest OS of an image and, for Windows, the resources it needs."""
    guest_os = normalize_guest_os(guest_os)
    if guest_os != WINDOWS:
        return {"guest_os": guest_os}
    minimums = image_minimums(guest_os, min_disk_gb)
    return {
        "guest_os": guest_os,
        "minimums": {
            "vcpus": minimums.vcpus,
            "memory_mb": minimums.memory_mb,
            "disk_gb": minimums.disk_size_gb,
        },
    }


def _selectable_images(ctx: ToolContext) -> list[dict[str, Any]]:
    """Images a new workspace can start from right now, with their runners."""
    images: list[dict[str, Any]] = []
    definitions = ImageDefinitionService(get_runner_service().image_lifecycle)
    for definition in definitions.list_visible(ctx.user, ctx.organization_id):
        if not definition.is_active or definition.status in _HIDDEN_DEFINITION_STATUSES:
            continue
        targets = []
        for build in definitions.list_builds(
            ctx.user, ctx.organization_id, definition.id
        ):
            instance = build.current_generation
            if (
                build.status != "active"
                or instance is None
                or build.runner.status != RunnerStatus.ONLINE.value
            ):
                continue
            targets.append(
                {
                    "runner_id": build.runner_id,
                    "runner": build.runner.name or str(build.runner_id)[:8],
                    "image_instance_id": instance.id,
                }
            )
        if targets:
            images.append(
                {
                    "image_id": definition.id,
                    "name": definition.name,
                    "kind": "organization",
                    "description": definition.description,
                    **_guest_facts(distro_guest_os(definition.base_distro)),
                    "targets": targets,
                }
            )
    for view in ImageVersionService().list_captured_images(
        ctx.user, ctx.organization_id
    ):
        line, latest = view.line, view.latest
        if (
            line.status != "active"
            or latest is None
            or latest.status != "ready"
            or line.runner.status != RunnerStatus.ONLINE.value
        ):
            continue
        images.append(
            {
                "image_id": line.id,
                "name": line.name,
                "kind": "captured",
                "description": f"Captured image, version {latest.generation}",
                **_guest_facts(latest.guest_os, latest.min_disk_size_gb),
                "targets": [
                    {
                        "runner_id": line.runner_id,
                        "runner": line.runner.name or str(line.runner_id)[:8],
                        "image_instance_id": latest.id,
                    }
                ],
            }
        )
    return images


def _image_option(image: dict[str, Any]) -> dict[str, Any]:
    """Model-facing image entry (internal image instance IDs omitted)."""
    return compact(
        {
            "image_id": image["image_id"],
            "name": image["name"],
            "kind": image["kind"],
            "description": image["description"],
            "guest_os": image["guest_os"],
            "minimums": image.get("minimums"),
            "runners": [target["runner"] for target in image["targets"]],
        }
    )


_IMAGE = resolve.Match[dict[str, Any]](
    kind="image",
    list_tool="workspace_options",
    id_of=lambda i: i["image_id"],
    names_of=lambda i: [i["name"]],
)
_RUNNER = resolve.Match[dict[str, Any]](
    kind="runner",
    list_tool="workspace_options",
    id_of=lambda t: t["runner_id"],
    names_of=lambda t: [t["runner"]],
)


def pick_image(
    ctx: ToolContext, ref: str | None, runner_ref: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(image, target)`` for workspace creation."""
    images = _selectable_images(ctx)
    if not images:
        raise ToolError(
            "No image is ready on an online runner. Ask the user to build an "
            "image or start a runner in OpenCuria."
        )
    if ref:
        image = resolve.pick(images, ref, _IMAGE)
    elif len(images) == 1:
        image = images[0]
    else:
        names = ", ".join(f"'{i['name']}'" for i in images[:10])
        raise ToolError(f"Several images are available; pass image as one of {names}.")
    targets = image["targets"]
    target = resolve.pick(targets, runner_ref, _RUNNER) if runner_ref else targets[0]
    return image, target


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def workspace_options_view(ctx: ToolContext) -> dict[str, Any]:
    """Return the images, runners, credentials and plugins a workspace may use."""
    data: dict[str, Any] = {}
    data["images"] = [_image_option(image) for image in _selectable_images(ctx)]
    data["runners"] = [
        {
            "runner_id": runner.id,
            "name": runner.name or str(runner.id)[:8],
            "online": runner.status == RunnerStatus.ONLINE.value,
            "defaults": {
                "vcpus": runner.qemu_default_vcpus,
                "memory_mb": runner.qemu_default_memory_mb,
                "disk_gb": runner.qemu_default_disk_size_gb,
            },
            "limits": {
                "vcpus": [runner.qemu_min_vcpus, runner.qemu_max_vcpus],
                "memory_mb": [runner.qemu_min_memory_mb, runner.qemu_max_memory_mb],
                "disk_gb": [
                    runner.qemu_min_disk_size_gb,
                    runner.qemu_max_disk_size_gb,
                ],
            },
        }
        for runner in get_runner_service().runner_lifecycle.list_runners(
            organization_id=ctx.organization_id
        )
    ]
    data["credentials"] = [
        {
            "credential_id": credential.id,
            "name": credential.name,
            "service": credential.service.name,
            "type": credential.service.credential_type,
            "scope": "personal" if credential.user_id else "organization",
        }
        for credential in resolve.list_credentials(ctx)
    ]
    data["plugins"] = [
        compact(
            {
                "plugin_id": plugin["id"],
                "name": plugin["name"],
                "description": plugin["description"],
                "required_credentials": [
                    requirement["service_name"]
                    for requirement in plugin["credential_requirements"]
                    if requirement["required"]
                ],
            }
        )
        for plugin in PluginService().list_visible(
            org_id=ctx.organization_id, user=ctx.user, admin=ctx.is_admin
        )
        if plugin["available"]
    ]
    return data
