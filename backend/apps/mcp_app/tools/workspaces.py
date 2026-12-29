"""Workspace tools: discover, inspect, create, configure and power workspaces."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

from asgiref.sync import sync_to_async

from apps.credentials.services.credentials import CredentialSvc
from apps.harness.permissions.approvals import Approval
from apps.mcp_app import resolve
from apps.mcp_app.context import ToolContext
from apps.mcp_app.errors import ToolError
from apps.mcp_app.registry import (
    Merge,
    Tenancy,
    ToolContract,
    ToolSpec,
    exactly,
    registrar,
)
from apps.mcp_app.results import compact, paginate
from apps.mcp_app.schema import OFFSET, enum, integer, limit, obj, string, string_list
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.workspace_lifecycle import WorkspaceEdit
from apps.runners.services.domains.workspace_provisioning import (
    Attachments,
    WorkspaceRequest,
)
from common.server_end import server_end
from common.workspace_lifecycle import WorkspaceStatus
from common.workspace_sharing import WorkspaceAccess, WorkspaceSharing

from .workspace_views import (
    pick_image,
    workspace_details,
    workspace_options_view,
    workspace_summary,
)

TOOLS: list[ToolSpec] = []
tool = registrar(TOOLS)

_WAIT_POLL_SECONDS = 2.0
#: States in which workspace_start has nothing to do but wait.
_STARTABLE_OR_STARTING = frozenset({"running", "stopped", "creating", "resuming"})

WORKSPACE_REF = string("Workspace ID or exact workspace name.")

#: Tools on one workspace act in its organization.
ON_WORKSPACE = Tenancy(refs=("workspace",))

WAIT_FOR_RUNNING = integer(
    "Seconds to wait until the workspace is running before returning "
    "(0 = return immediately, max 120).",
    minimum=0,
    maximum=120,
    default=0,
)

RESOURCES = {
    "vcpus": integer("Virtual CPUs (runner default when omitted).", minimum=1),
    "memory_mb": integer("Memory in MB, e.g. 4096 (runner default).", minimum=256),
    "disk_gb": integer("Disk size in GB (runner default).", minimum=1),
}


def _list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    workspaces = resolve.list_workspaces(ctx)
    query = (args.get("query") or "").strip().casefold()
    status = args.get("status")
    rows = [
        workspace_summary(w)
        for w in workspaces
        if (not query or query in (w.name or "").casefold())
        and (not status or str(w.status) == status)
    ]
    page, meta = paginate(
        rows, limit=args.get("limit", 50), offset=args.get("offset", 0)
    )
    return {"workspaces": page, **meta}


@tool(
    ToolContract(
        "workspace_list",
        title="List workspaces",
        read_only=True,
        input_schema=obj(
            {
                "query": string(
                    "Optional case-insensitive filter on the workspace name."
                ),
                "status": enum(
                    ["creating", "running", "stopped", "failed"],
                    "Optional status filter.",
                ),
                "limit": limit(50, 200),
                "offset": OFFSET,
            }
        ),
        description="""
            List the user's workspaces (isolated VMs in which agents work) and those
            other members share with them, newest first, with status (creating,
            running, stopped, failed), whether an agent is currently working in it
            (agent_running) and the base image. Shared ones name their owner and
            the user's access: previews, use (chats, Git, desktop, terminal,
            files) or manage (also start, stop, edit, delete). Use workspace_get
            for attached plugins, credentials, chats and schedules.
        """,
        tenancy=Tenancy(
            merge=Merge("workspaces", sort_key="created_at", descending=True)
        ),
    )
)
async def workspace_list(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """List workspaces (the ``workspace_list`` tool)."""
    return await sync_to_async(_list)(ctx, args)


@tool(
    ToolContract(
        "workspace_get",
        title="Get workspace details",
        read_only=True,
        input_schema=obj({"workspace": WORKSPACE_REF}, ("workspace",)),
        description="""
            Get one workspace in detail: status and lifecycle diagnostics, runner,
            image version (update_available), resources, attached credentials,
            plugins with readiness (missing credentials), the 5 most recent chats
            and its scheduled tasks.
        """,
        tenancy=ON_WORKSPACE,
    )
)
async def workspace_get(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Get workspace details (the ``workspace_get`` tool)."""

    def build() -> dict[str, Any]:
        return workspace_details(
            ctx,
            resolve.workspace(ctx, args["workspace"], access=WorkspaceAccess.PREVIEWS),
        )

    return await sync_to_async(build)()


@tool(
    ToolContract(
        "workspace_options",
        title="List workspace options",
        read_only=True,
        input_schema=obj({}),
        description="""
            List the choices for workspace_create and workspace_update: images that
            are ready on an online runner with their guest OS (linux or windows;
            Windows images list the minimum resources they need), runners with
            resource defaults and limits, credentials the user can attach (API
            tokens, SSH keys, env files; names only, never secrets) and the
            plugins workspaces can enable with the credentials they require.
        """,
        tenancy=Tenancy(grouped=True),
    )
)
async def workspace_options(ctx: ToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """List workspace options (the ``workspace_options`` tool)."""
    return await sync_to_async(workspace_options_view)(ctx)


def _settled(workspace: resolve.VisibleWorkspace) -> bool:
    """Whether the workspace runs or failed, with no operation in flight."""
    return not workspace.active_operation and workspace.status in {
        WorkspaceStatus.RUNNING.value,
        WorkspaceStatus.FAILED.value,
    }


def _summary_of(
    ctx: ToolContext, workspace_id: uuid.UUID
) -> tuple[resolve.VisibleWorkspace, dict[str, Any]]:
    workspace = resolve.workspace(
        ctx, str(workspace_id), access=WorkspaceAccess.PREVIEWS
    )
    return workspace, workspace_summary(workspace)


async def _status_result(
    ctx: ToolContext, workspace_id: uuid.UUID, wait_seconds: int, pending_hint: str
) -> dict[str, Any]:
    """Return the workspace summary after an optional wait, with a next step.

    With *wait_seconds*, polls until the workspace runs or fails, or the server
    ends.
    """
    deadline = time.monotonic() + wait_seconds
    workspace, data = await sync_to_async(_summary_of)(ctx, workspace_id)
    while (
        not _settled(workspace)
        and time.monotonic() < deadline
        and not server_end.has_begun
    ):
        await asyncio.sleep(_WAIT_POLL_SECONDS)
        workspace, data = await sync_to_async(_summary_of)(ctx, workspace_id)
    if workspace.status == WorkspaceStatus.RUNNING.value and not (
        workspace.active_operation
    ):
        data["next_step"] = "The workspace is running; chats can be started."
    elif workspace.status == WorkspaceStatus.FAILED.value:
        data["next_step"] = (
            "The workspace failed. Check lifecycle_diagnostic with workspace_get."
        )
    else:
        data["next_step"] = pending_hint
    return data


def _quoted(names: list[str]) -> str:
    return ", ".join(f"'{name}'" for name in names)


def _credentials_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Attaching credentials a workspace does not have yet needs approval.

    They become readable by everything that runs in that workspace.
    """
    refs = list(args.get("credentials") or [])
    if not refs:
        return None
    target: list[uuid.UUID] = []
    try:
        if "workspace" in args:
            workspace = resolve.workspace(
                ctx, args["workspace"], access=WorkspaceAccess.OWNER
            )
            where, target = f"workspace '{workspace.name}'", [workspace.id]
            attached = {
                credential.id
                for credential in CredentialSvc().list_workspace_credentials(
                    workspace.id
                )
            }
        else:
            where = f"new workspace '{args['name'].strip()}'"
            attached = set()
        wanted = resolve.credential_ids(ctx, refs)
        names = {
            credential.id: credential.name
            for credential in resolve.list_credentials(ctx)
        }
    except ToolError:
        name = args.get("workspace") or args.get("name")
        return Approval(f"attach credentials {_quoted(refs)} to workspace '{name}'")
    added = [cid for cid in wanted if cid not in attached]
    if not added:
        return None
    return Approval(
        f"attach credentials {_quoted([names[cid] for cid in added])} to {where}",
        exactly(args, *target, *added),
    )


def _elsewhere(
    ctx: ToolContext, args: dict[str, Any]
) -> resolve.VisibleWorkspace | None:
    """Return the workspace *args* names unless it is the agent's own."""
    try:
        workspace = resolve.workspace(
            ctx, args["workspace"], access=WorkspaceAccess.MANAGE
        )
    except ToolError:
        return None  # The call fails without effect.
    return None if workspace.id == ctx.workspace_id else workspace


def _plugins_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Plugins run code and give tools to the agents of the other workspace."""
    if "plugins" not in args or (workspace := _elsewhere(ctx, args)) is None:
        return None
    chosen = _quoted(list(args["plugins"])) or "none"
    return Approval(
        f"set the plugins of workspace '{workspace.name}' to {chosen}",
        exactly(args, workspace.id),
    )


#: What members may do at each sharing level, as approvals name it.
_SHARED_FOR = {
    WorkspaceSharing.PREVIEWS: "its previews",
    WorkspaceSharing.USE: "its chats, Git, desktop, terminal and files",
    WorkspaceSharing.MANAGE: "everything but sharing, credentials and plugins",
}


def _sharing_approval(_ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Members then reach what runs in the workspace, its credentials included."""
    sharing = args.get("sharing")
    if sharing not in _SHARED_FOR:
        return None
    return Approval(
        f"share workspace '{args['workspace']}' with every member of the "
        f"organization ({_SHARED_FOR[WorkspaceSharing(sharing)]})"
    )


def _update_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Credentials, sharing and another workspace's plugins need approval."""
    rules = (_credentials_approval, _plugins_approval, _sharing_approval)
    found = [approval for rule in rules if (approval := rule(ctx, args)) is not None]
    if not found:
        return None
    return Approval(
        " and ".join(approval.reason for approval in found),
        exactly(args) + "".join(approval.subject for approval in found),
    )


def _delete_approval(ctx: ToolContext, args: dict[str, Any]) -> Approval | None:
    """Nothing brings a deleted workspace back."""
    try:
        workspace = resolve.workspace(
            ctx, args["workspace"], access=WorkspaceAccess.MANAGE
        )
    except ToolError:
        return None  # The call fails without effect.
    return Approval(
        f"permanently delete workspace '{workspace.name}' with its files and chats",
        str(workspace.id),
    )


@tool(
    ToolContract(
        "workspace_create",
        title="Create workspace",
        input_schema=obj(
            {
                "name": string("Workspace name, e.g. 'billing-service'.", minLength=1),
                "image": string(
                    "Image ID or name from workspace_options. Optional when exactly "
                    "one image is available."
                ),
                "runner": string(
                    "Runner ID or name; defaults to the first online runner that has "
                    "the image."
                ),
                "credentials": string_list(
                    "Credential IDs or names to attach (see workspace_options)."
                ),
                "plugins": string_list("Plugin IDs, slugs or names to enable."),
                **RESOURCES,
                "wait_seconds": WAIT_FOR_RUNNING,
            },
            ("name",),
        ),
        description="""
            Create a new workspace VM from an image. Provisioning runs in the
            background and usually takes one to a few minutes; pass wait_seconds
            to wait for it, or poll workspace_get until status is 'running'.
            Call workspace_options first to see images, credentials and plugins.
        """,
        approval=_credentials_approval,
    )
)
async def workspace_create(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Create workspace (the ``workspace_create`` tool)."""

    def plan() -> dict[str, Any]:
        image, target = pick_image(ctx, args.get("image"), args.get("runner"))
        credential_ids = resolve.credential_ids(ctx, args.get("credentials") or [])
        return {
            "image": image,
            "target": target,
            "plugin_ids": resolve.plugin_ids(ctx, args.get("plugins") or []),
            "credential_ids": credential_ids,
        }

    prepared = await sync_to_async(plan)()
    (
        workspace,
        _task,
    ) = await get_runner_service().workspace_provisioning.create_workspace(
        WorkspaceRequest(
            image_instance_id=prepared["target"]["image_instance_id"],
            name=args["name"].strip(),
            runner_id=prepared["target"]["runner_id"],
            qemu_vcpus=args.get("vcpus"),
            qemu_memory_mb=args.get("memory_mb"),
            qemu_disk_size_gb=args.get("disk_gb"),
            attachments=Attachments(prepared["credential_ids"], prepared["plugin_ids"]),
        ),
        user=ctx.user,
        organization_id=ctx.organization_id,
    )
    data = await _status_result(
        ctx,
        workspace.id,
        args.get("wait_seconds", 0),
        "Provisioning continues in the background; call workspace_get (or "
        "workspace_start with wait_seconds) until status is 'running'.",
    )
    data["image"] = prepared["image"]["name"]
    data["guest_os"] = prepared["image"]["guest_os"]
    data["runner"] = prepared["target"]["runner"]
    return data


@tool(
    ToolContract(
        "workspace_update",
        title="Update workspace",
        destructive=True,
        idempotent=True,
        input_schema=obj(
            {
                "workspace": WORKSPACE_REF,
                "name": string("New workspace name.", minLength=1),
                "plugins": string_list(
                    "Complete list of plugins to enable (replaces the current "
                    "selection; [] disables all). To toggle one plugin use "
                    "plugin_set_active instead."
                ),
                "credentials": string_list(
                    "Complete list of credentials to attach (replaces the current "
                    "selection; [] detaches all)."
                ),
                **RESOURCES,
                "desktop_width": integer("Desktop width in pixels.", minimum=640),
                "desktop_height": integer("Desktop height in pixels.", minimum=480),
                "sharing": enum(
                    list(WorkspaceSharing.values),
                    "Share with every member of the organization: 'previews' "
                    "(open its web previews), 'use' (also chats, Git, desktop, "
                    "terminal, files) or 'manage' (also start, stop, edit, "
                    "delete); 'private' stops sharing. Owner only.",
                ),
            },
            ("workspace",),
        ),
        description="""
            Rename a workspace, replace its enabled plugins or attached credentials,
            change its resources and desktop size, or share it with the
            organization's members. Only the fields you pass change. Resource
            changes apply on the next start; credential changes are synced into a
            running workspace. Members who manage a shared workspace cannot
            change its sharing, credentials or plugins.
        """,
        approval=_update_approval,
        tenancy=ON_WORKSPACE,
    )
)
async def workspace_update(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Update workspace (the ``workspace_update`` tool)."""
    changes = set(args) - {"workspace"}
    if not changes:
        raise ToolError("Pass at least one field to change besides workspace.")

    def plan() -> dict[str, Any]:
        workspace = resolve.workspace(
            ctx, args["workspace"], access=WorkspaceAccess.MANAGE
        )
        credential_ids = (
            resolve.credential_ids(ctx, args["credentials"])
            if "credentials" in args
            else None
        )
        plugin_ids = (
            resolve.plugin_ids(ctx, args["plugins"]) if "plugins" in args else None
        )
        return {
            "workspace": workspace,
            "credential_ids": credential_ids,
            "plugin_ids": plugin_ids,
        }

    prepared = await sync_to_async(plan)()
    updated = await get_runner_service().workspace_lifecycle.update_workspace(
        prepared["workspace"].id,
        WorkspaceEdit(
            name=args.get("name"),
            credential_ids=prepared["credential_ids"],
            plugin_ids=prepared["plugin_ids"],
            resources=(args.get("vcpus"), args.get("memory_mb"), args.get("disk_gb")),
            desktop=(args.get("desktop_width"), args.get("desktop_height")),
            sharing=WorkspaceSharing(args["sharing"]) if "sharing" in args else None,
        ),
        user=ctx.user,
        organization_id=ctx.organization_id,
    )

    def result() -> dict[str, Any]:
        data = workspace_details(
            ctx,
            resolve.workspace(
                ctx, str(updated.workspace.id), access=WorkspaceAccess.PREVIEWS
            ),
        )
        sync_status = updated.credential_sync_status
        if sync_status not in ("not_required", "synced"):
            data["credential_sync"] = compact(
                {
                    "status": sync_status,
                    "detail": updated.credential_sync_detail,
                }
            )
        data["updated_fields"] = sorted(changes)
        return data

    return await sync_to_async(result)()


@tool(
    ToolContract(
        "workspace_start",
        title="Start workspace",
        idempotent=True,
        input_schema=obj(
            {"workspace": WORKSPACE_REF, "wait_seconds": WAIT_FOR_RUNNING},
            ("workspace",),
        ),
        description="""
            Start (resume) a stopped workspace. Chats need a running workspace.
            Starting takes a few seconds to a minute; pass wait_seconds to wait
            until it runs. Starting an already running workspace is a no-op.
        """,
        tenancy=ON_WORKSPACE,
    )
)
async def workspace_start(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Start workspace (the ``workspace_start`` tool)."""
    workspace = await sync_to_async(resolve.workspace)(
        ctx, args["workspace"], access=WorkspaceAccess.MANAGE
    )
    status = workspace.status
    if status == WorkspaceStatus.STOPPED.value and not workspace.active_operation:
        await get_runner_service().workspace_lifecycle.resume_workspace(workspace.id)
    elif status not in _STARTABLE_OR_STARTING:
        raise ToolError(
            f"Workspace '{workspace.name}' is {workspace.status} and cannot be "
            "started now. Check it with workspace_get."
        )
    return await _status_result(
        ctx,
        workspace.id,
        args.get("wait_seconds", 0),
        "The workspace is starting; call workspace_get or workspace_start with "
        "wait_seconds until status is 'running'.",
    )


@tool(
    ToolContract(
        "workspace_stop",
        title="Stop workspace",
        destructive=True,
        idempotent=True,
        input_schema=obj({"workspace": WORKSPACE_REF}, ("workspace",)),
        description="""
            Stop a running workspace to free runner resources. Files on its disk
            are kept; running agents and processes are interrupted. Stopping an
            already stopped workspace is a no-op.
        """,
        tenancy=ON_WORKSPACE,
    )
)
async def workspace_stop(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Stop workspace (the ``workspace_stop`` tool)."""
    workspace = await sync_to_async(resolve.workspace)(
        ctx, args["workspace"], access=WorkspaceAccess.MANAGE
    )
    if workspace.status != WorkspaceStatus.STOPPED.value:
        await get_runner_service().workspace_lifecycle.stop_workspace(workspace.id)
    _stopped, data = await sync_to_async(_summary_of)(ctx, workspace.id)
    return data


@tool(
    ToolContract(
        "workspace_delete",
        title="Delete workspace",
        destructive=True,
        input_schema=obj({"workspace": WORKSPACE_REF}, ("workspace",)),
        description="""
            Permanently delete a workspace and its disk; its chats and scheduled
            tasks go with it. This cannot be undone; confirm with the user first
            unless they asked for it explicitly.
        """,
        approval=_delete_approval,
        tenancy=ON_WORKSPACE,
    )
)
async def workspace_delete(ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """Delete workspace (the ``workspace_delete`` tool)."""
    workspace = await sync_to_async(resolve.workspace)(
        ctx, args["workspace"], access=WorkspaceAccess.MANAGE
    )
    await get_runner_service().workspace_lifecycle.remove_workspace(workspace.id)
    return {
        "workspace_id": workspace.id,
        "name": workspace.name,
        "deleted": True,
        "note": "Deletion runs in the background; the workspace disappears from "
        "workspace_list once the runner confirms it.",
    }
