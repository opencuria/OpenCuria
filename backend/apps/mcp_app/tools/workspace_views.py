"""Workspace payloads of the MCP tools: summaries, details, images and options."""

from __future__ import annotations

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
from apps.runners.services.workspace_reads import WorkspaceReadService
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.guest_os import WINDOWS, normalize_guest_os

#: Image recipe states hidden from new workspaces (mirrors the webapp).
_HIDDEN_DEFINITION_STATUSES = frozenset(
    {"deleted", "pending_deletion", "deleting", "delete_failed", "deactivated"}
)


def _image_ref(workspace: Any) -> dict[str, Any] | None:
    """Image name, version and whether a newer version exists."""
    ref = ImageVersionService().version_ref(workspace.base_image_instance)
    if ref is None:
        return None
    return compact(
        {
            "name": ref["name"],
            "version": ref["version"],
            "guest_os": workspace.guest_os,
            "update_available": ref["update_available"] or None,
        }
    )


def workspace_summary(workspace: Any) -> dict[str, Any]:
    """Compact list entry for a workspace."""
    summary = WorkspaceReadService().summary(workspace)
    return compact(
        {
            "workspace_id": workspace.id,
            "name": workspace.name,
            "status": str(workspace.status),
            "operation": workspace.active_operation or None,
            "agent_running": bool(
                getattr(workspace, "has_active_harness_session", False)
            ),
            "runner_online": summary["runner_online"],
            "image": summary["base_image_name"],
            "needs_intervention": workspace.intervention_required or None,
            "last_activity_at": workspace.last_activity_at,
        }
    )


def workspace_details(ctx: ToolContext, workspace: Any) -> dict[str, Any]:
    """Full workspace view with attachments, chats and schedules."""
    data = workspace_summary(workspace)
    runner = workspace.runner
    data.update(
        compact(
            {
                "lifecycle_diagnostic": workspace.lifecycle_diagnostic or None,
                "runner": compact(
                    {"runner_id": runner.id, "name": runner.name or None}
                ),
                "image": _image_ref(workspace),
                "resources": compact(
                    {
                        "vcpus": workspace.qemu_vcpus,
                        "memory_mb": workspace.qemu_memory_mb,
                        "disk_gb": workspace.qemu_disk_size_gb,
                    }
                ),
                "desktop": f"{workspace.desktop_width}x{workspace.desktop_height}",
                "repos": list(getattr(workspace, "repos", None) or []),
                "created_at": workspace.created_at,
                "credentials": [
                    {
                        "credential_id": credential.id,
                        "name": credential.name,
                        "type": credential.service.credential_type,
                    }
                    for credential in CredentialSvc().list_workspace_credentials(
                        workspace.id
                    )
                    if credential.service.credential_type != "provider_secret"
                ],
            }
        )
    )
    data["plugins"] = [
        compact(
            {
                "plugin_id": plugin["id"],
                "name": plugin["name"],
                "enabled": plugin["workspace_enabled"],
                "ready": plugin["ready"],
                "missing_credentials": [
                    gap.get("service_name") or gap.get("key")
                    for gap in plugin["missing_required_credentials"]
                ],
            }
        )
        for plugin in WorkspacePluginService().list_workspace_plugins(
            workspace=workspace, org_id=ctx.organization_id
        )
    ]
    chats = ConversationService().list_conversations(
        organization_id=ctx.organization_id, workspace_ids=[workspace.id]
    )
    data["recent_chats"] = [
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
    data["total_chats"] = len(chats)
    data["scheduled_tasks"] = [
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
    return data


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def _guest_facts(guest_os: str | None, min_disk_gb: int | None = None) -> dict:
    """Guest OS of an image and, for Windows, the resources it needs."""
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
                or build.runner.status != RunnerStatus.ONLINE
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
        line, latest = view["line"], view["latest"]
        if (
            line.status != "active"
            or latest is None
            or latest.status != "ready"
            or line.runner.status != RunnerStatus.ONLINE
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


def pick_image(ctx: ToolContext, ref: str | None, runner_ref: str | None):
    """Return ``(image, target)`` for workspace creation."""
    images = _selectable_images(ctx)
    if not images:
        raise ToolError(
            "No image is ready on an online runner. Ask the user to build an "
            "image or start a runner in OpenCuria."
        )
    if ref:
        image = resolve.pick(
            images,
            ref,
            kind="image",
            list_tool="workspace_options",
            id_of=lambda i: i["image_id"],
            names_of=lambda i: [i["name"]],
        )
    elif len(images) == 1:
        image = images[0]
    else:
        names = ", ".join(f"'{i['name']}'" for i in images[:10])
        raise ToolError(f"Several images are available; pass image as one of {names}.")
    targets = image["targets"]
    if runner_ref:
        target = resolve.pick(
            targets,
            runner_ref,
            kind="runner",
            list_tool="workspace_options",
            id_of=lambda t: t["runner_id"],
            names_of=lambda t: [t["runner"]],
        )
    else:
        target = targets[0]
    return image, target


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def workspace_options_view(ctx: ToolContext) -> dict[str, Any]:
    data: dict[str, Any] = {}
    data["images"] = [_image_option(image) for image in _selectable_images(ctx)]
    data["runners"] = [
        {
            "runner_id": runner.id,
            "name": runner.name or str(runner.id)[:8],
            "online": runner.status == RunnerStatus.ONLINE,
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
