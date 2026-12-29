"""In-process access to the management MCP server for workspace agents.

The plugins OpenCuria ships with the MCP transport ``builtin`` (OpenCuria
Control, Apps) connect a harness run to the server over in-memory streams;
each shows the agent only its own tools (``tool_policy``). The agent acts as
the member who started the run (the workspace owner, or a member it is shared
with for use), bounded by that member's role in the workspace's organization
and by its own chat: it never drives that chat's tree, never works in a looser mode and asks
the user before the tools' high-impact calls (``ToolSpec.approval``).
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import anyio
from asgiref.sync import sync_to_async
from mcp.shared.memory import create_client_server_memory_streams

from apps.harness.mcp_client.builtin import BuiltinServer
from apps.harness.permissions.approvals import Approval
from apps.organizations.services.organizations import OrganizationService
from apps.runners.services.composition import get_runner_service
from apps.runners.services.domains.workspace_access import workspace_allows
from common.workspace_sharing import WorkspaceAccess

from .context import ContextError, ToolContext
from .server import create_mcp_server, required_approval


def agent_context(
    workspace_id: uuid.UUID,
    organization_id: uuid.UUID,
    *,
    session_id: str = "",
    mode: str = "",
    user_id: str = "",
) -> ToolContext:
    """Return the context the agent in *workspace_id* calls tools with.

    *session_id* is the calling chat; any *mode* but ``build`` counts as
    ``plan`` (fail closed). The agent acts for *user_id*, the member who
    started the run; without one, for the workspace owner.

    Raises:
        ContextError: When the workspace is gone or belongs to another
            organization, or that member may no longer use it.
    """
    workspace = get_runner_service().runner_lifecycle.get_workspace_or_none(
        workspace_id
    )
    foreign = ContextError("The workspace does not belong to the organization.")
    if workspace is None:
        raise foreign
    org_id = workspace.organization_id
    # Harness callers may pass the organization id as a string.
    if str(org_id) != str(organization_id):
        raise foreign
    try:
        acting_id = int(user_id) if user_id else workspace.created_by_id
    except ValueError:
        raise ContextError("The run has no valid user.") from None
    membership = OrganizationService().get_active_membership(acting_id, org_id)
    if membership is None or not workspace_allows(
        workspace, acting_id, WorkspaceAccess.USE
    ):
        raise ContextError("The run's user may no longer use this workspace.")
    try:
        session = uuid.UUID(str(session_id)) if session_id else None
    except ValueError:
        session = None
    return ToolContext(
        user=membership.user,
        organization_id=org_id,
        organization_name=membership.organization.name,
        role=str(membership.role),
        workspace_id=workspace.id,
        session_id=session,
        mode="build" if mode == "build" else "plan",
    )


@asynccontextmanager
async def connect(
    workspace_id: uuid.UUID,
    organization_id: uuid.UUID,
    *,
    session_id: str = "",
    mode: str = "",
    user_id: str = "",
) -> AsyncGenerator[BuiltinServer]:
    """Yield the client streams and approval policy of a server for one run."""
    ctx = await sync_to_async(agent_context)(
        workspace_id, organization_id, session_id=session_id, mode=mode, user_id=user_id
    )
    server = create_mcp_server(ctx)

    async def check(name: str, arguments: dict[str, Any]) -> Approval | None:
        return await required_approval(ctx, name, arguments)

    async with (
        create_client_server_memory_streams() as (client, (read, write)),
        anyio.create_task_group() as task_group,
    ):
        task_group.start_soon(
            lambda: server.run(read, write, server.create_initialization_options())
        )
        try:
            yield BuiltinServer(streams=client, approval=check)
        finally:
            task_group.cancel_scope.cancel()
