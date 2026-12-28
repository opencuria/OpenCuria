"""Fixtures for MCP tool tests: an organization, a user, a runner, a workspace."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, replace
from types import ModuleType
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from mcp.types import CallToolResult, TextContent

from apps.accounts.models import User
from apps.mcp_app import server
from apps.mcp_app.context import OrganizationRole, Principal, ToolContext
from apps.mcp_app.public import call_public_tool
from apps.mcp_app.registry import ToolArgs, ToolResult, ToolSpec
from apps.mcp_app.server import call_tool
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.runners.enums import RunnerStatus
from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace
from common.workspace_lifecycle import WorkspaceStatus
from tests.apps.accounts.factories import create_user
from tests.apps.runners.factories import create_image, create_workspace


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


async def approval_reason(
    ctx: ToolContext, tool: str, arguments: ToolArgs
) -> str | None:
    """Return why *ctx*'s user must approve this call, or None."""
    approval = await server.required_approval(ctx, tool, arguments)
    return approval and approval.reason


def text_of(result: CallToolResult) -> str:
    """Return the text of a tool result (the dispatcher sends one text item)."""
    (content,) = result.content
    assert isinstance(content, TextContent), content
    return content.text


def tools_of(*modules: ModuleType) -> Callable[..., Iterator[list[str]]]:
    """Return an autouse fixture that fails a test calling tools of other modules.

    Bind it in a test module (``served = tools_of(context)``): every tool a
    call reaches through the dispatcher during one of the module's tests must
    be declared in one of *modules*, so a file named after a tool module keeps
    testing that module's tools when tools move. The fixture value lists the
    modules of the tools the test called, in call order.
    """
    allowed = {module.__name__ for module in modules}

    @pytest.fixture(autouse=True)
    def served_tools(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
        reached: list[str] = []
        available = server.tools_for

        def recording(spec: ToolSpec) -> ToolSpec:
            async def handler(ctx: ToolContext, args: ToolArgs) -> ToolResult:
                reached.append(spec.handler.__module__)
                return await spec.handler(ctx, args)

            return replace(spec, handler=handler)

        monkeypatch.setattr(
            server, "tools_for", lambda ctx: [*map(recording, available(ctx))]
        )
        yield reached
        foreign = sorted({module for module in reached if module not in allowed})
        assert not foreign, (
            f"called tools of {foreign} beside {sorted(set(reached) - set(foreign))}"
        )

    return served_tools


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


async def public_ok(
    principal: Principal, tool: str, /, **arguments: Any
) -> dict[str, Any]:
    """Call a tool as a client outside OpenCuria; fail on tool errors."""
    result = await call_public_tool(principal, tool, arguments)
    text = text_of(result)
    assert not result.isError, text
    assert result.structuredContent is not None
    assert json.loads(text) == result.structuredContent
    return result.structuredContent


async def public_fails(principal: Principal, tool: str, /, **arguments: Any) -> str:
    """Call a tool as a client outside OpenCuria that must fail; return the error."""
    result = await call_public_tool(principal, tool, arguments)
    text = text_of(result)
    assert result.isError, text
    return text


@dataclass
class Tenant:
    """Another organization of the world's user, with its own workspace."""

    org: Organization
    runner: Runner
    workspace: Workspace


def add_organization(
    world: World, *, name: str, role: str = "member", workspace: str = "billing-api"
) -> Tenant:
    """Make the world's user a member of a second organization with a workspace."""
    org = Organization.objects.create(name=name, slug=f"org-{uuid.uuid4().hex[:10]}")
    Membership.objects.create(user=world.user, organization=org, role=role)
    runner = Runner.objects.create(
        organization=org,
        name=f"{name} runner",
        api_token_hash=uuid.uuid4().hex,
        status=RunnerStatus.ONLINE,
    )
    created = create_workspace(
        runner=runner,
        created_by=world.user,
        name=workspace,
        status=WorkspaceStatus.RUNNING,
        base_image_instance=create_image(runner),
    )
    return Tenant(org=org, runner=runner, workspace=created)


def principal_of(world: World, *tenants: Tenant, role: str = "member") -> Principal:
    """Return the world's user as a client outside OpenCuria sees them.

    The user is a *role* of the world's organization and belongs to *tenants*.
    """
    Membership.objects.filter(user=world.user, organization=world.org).update(role=role)
    memberships = {
        membership.organization_id: membership.role
        for membership in Membership.objects.filter(user=world.user)
    }
    organizations = [world.org, *(tenant.org for tenant in tenants)]
    return Principal(
        user=world.user,
        organizations=tuple(
            OrganizationRole(
                organization_id=org.id,
                name=org.name,
                slug=org.slug,
                role=memberships[org.id],
            )
            for org in organizations
        ),
        credential="api_key:test",
    )
