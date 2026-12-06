"""Fixtures for MCP tool tests: an organization, a user, a runner, a workspace."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from mcp.types import CallToolResult, TextContent

from apps.accounts.models import User
from apps.accounts.tests.factories import create_user
from apps.mcp_app.context import ToolContext
from apps.mcp_app.server import call_tool
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from apps.runners.tests.factories import create_image, create_workspace
from common.workspace_lifecycle import WorkspaceStatus


@dataclass
class World:
    """Persisted fixture graph shared by the domain tests."""

    org: Organization
    user: User
    runner: Runner
    workspace: Workspace

    def ctx(
        self,
        *,
        user: User | None = None,
        role: str = "member",
    ) -> ToolContext:
        return ToolContext(
            user=user or self.user,
            organization_id=self.org.id,
            organization_name=self.org.name,
            role=role,
            workspace_id=self.workspace.id,
        )


def _build_world() -> World:
    org = Organization.objects.create(
        name="MCP Org", slug=f"mcp-org-{uuid.uuid4().hex[:10]}"
    )
    user = create_user(f"mcp-{uuid.uuid4().hex[:8]}@example.com")
    Membership.objects.create(user=user, organization=org, role=MembershipRole.MEMBER)
    runner = Runner.objects.create(
        organization=org,
        name="local-qemu",
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    workspace = create_workspace(
        runner=runner,
        created_by=user,
        name="billing-api",
        status=WorkspaceStatus.RUNNING,
        # An ownerless capture: the member cannot start new workspaces from it.
        base_image_instance=create_image(runner),
    )
    return World(org=org, user=user, runner=runner, workspace=workspace)


@pytest.fixture
async def world(transactional_db, monkeypatch) -> AsyncIterator[World]:
    """Organization member with one online runner and one running workspace."""
    from apps.harness.execution import service as process_service
    from apps.harness.services import HarnessService

    # Domain adapter tests inject an execution service explicitly. Cross-process
    # production composition has its own durable-command integration tests.
    service = HarnessService()
    monkeypatch.setattr(process_service._process, "service", service)
    yield await sync_to_async(_build_world)()
    await service.shutdown_runs()


@pytest.fixture
async def codex_account(world: World):
    """Connect a synthetic ChatGPT account without contacting a provider."""
    from apps.harness.provider_accounts.service import ProviderAccountService

    return await sync_to_async(ProviderAccountService().save_account)(
        organization_id=world.org.id,
        user=world.user,
        provider="chatgpt",
        payload={
            "label": "MCP Codex test",
            "access": "test-access",
            "refresh": "test-refresh",
            "account_id": "test-account",
            "expires": int(time.time() * 1000) + 3600_000,
        },
    )


def text_of(result: CallToolResult) -> str:
    """Return the text of a tool result (the dispatcher sends one text item)."""
    (content,) = result.content
    assert isinstance(content, TextContent), content
    return content.text


async def call(ctx: ToolContext, tool: str, /, **arguments: Any) -> CallToolResult:
    """Run a tool through the real dispatcher (validation + error mapping)."""
    return await call_tool(ctx, tool, arguments)


async def ok(ctx: ToolContext, tool: str, /, **arguments: Any) -> dict[str, Any]:
    """Call a tool and return its structured result, failing on tool errors."""
    result = await call(ctx, tool, **arguments)
    text = text_of(result)
    assert not result.isError, text
    assert result.structuredContent is not None
    assert json.loads(text) == result.structuredContent
    return result.structuredContent


async def fails(ctx: ToolContext, tool: str, /, **arguments: Any) -> str:
    """Call a tool that must fail and return its error text."""
    result = await call(ctx, tool, **arguments)
    text = text_of(result)
    assert result.isError, text
    return text
