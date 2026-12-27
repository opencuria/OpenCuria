"""Tools, plugin MCP servers and shared options of one admitted turn.

Native and external runs open the same workbench around their engines.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, TypedDict

import structlog

from apps.harness import tools as harness_tools
from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.guest import guest_of
from apps.harness.agent_settings.service import (
    ComputerUseConfigService,
    ComputerUseSettings,
)
from apps.harness.browser.secrets import WorkspaceLoginSecrets
from apps.harness.contracts.handover import PauseGate
from apps.harness.interactions.service import InteractionService
from apps.harness.mcp_client.reload import PluginReloader, PluginSource
from apps.harness.mcp_client.runtime import McpRuntime, RunScope
from apps.harness.mcp_client.server_entries import skips_for_log
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.providers.base import LLMMessage
from apps.harness.runs.state import AdmittedTurn
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.skill import SkillCatalog
from apps.plugins.services.runtime_snapshot import PreparedPluginRuntime
from apps.runners.services.workspace_plugin_runtime import WorkspacePluginRuntimeService
from common.database_outages import outlast_outage_sync

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class GateCallbacks:
    """The permission and question gates a turn's engine awaits."""

    on_permission: Callable[..., Awaitable[str]]
    on_question: Callable[..., Awaitable[list[Any]]]


def gate_callbacks(
    interactions: InteractionService,
    session: HarnessSession,
    assistant: HarnessMessage,
    pause: PauseGate,
) -> GateCallbacks:
    """Bind the user gates of *assistant*'s turn to the interaction service.

    While the user is asked, the turn may leave this worker through *pause*.
    """

    async def on_permission(*, repeated: bool = False, **request: object) -> str:
        return await interactions.request_permission(
            session, assistant, pause=pause, repeated=repeated, **request
        )

    async def on_question(*, repeated: bool = False, **request: object) -> list[Any]:
        return await interactions.ask_question(
            session, assistant, pause=pause, repeated=repeated, **request
        )

    return GateCallbacks(on_permission=on_permission, on_question=on_question)


class TurnScope(TypedDict):
    """The run options every engine gets from its admitted turn."""

    max_steps: int | None
    depth: int
    max_depth: int
    history: list[LLMMessage]
    session_id: str
    workspace_id: str
    organization_id: str


@dataclass(frozen=True)
class TurnSetup:
    """An admitted turn with the settings its tools and plugin servers use."""

    turn: AdmittedTurn
    agent_name: str
    computer_options: ComputerUseSettings
    plugin_runtime: WorkspacePluginRuntimeService
    #: The member who started the run; OpenCuria's own tools act for them.
    user_id: int | None = None

    @property
    def session_id(self) -> str:
        """Session UUID string (the run key)."""
        return str(self.turn["session"].id)

    @property
    def turn_id(self) -> str:
        """Assistant message UUID string (owner of the turn's resources)."""
        return str(self.turn["assistant"].id)

    @property
    def workspace_id(self) -> uuid.UUID:
        """Workspace of the session."""
        return self.turn["session"].workspace_id


def turn_scope(
    turn: AdmittedTurn, agent_name: str, computer_options: ComputerUseSettings
) -> TurnScope:
    """Return the shared run options; only Computer Use bounds its steps."""
    session = turn["session"]
    return {
        "max_steps": computer_options["max_steps"]
        if agent_name == "computeruse"
        else None,
        "depth": turn["depth"],
        "max_depth": turn["max_depth"],
        "history": turn["history"],
        "session_id": str(session.id),
        "workspace_id": str(session.workspace_id),
        "organization_id": str(turn["organization_id"]),
    }


async def base_tools(
    accessor: WorkspaceAccessor | None,
    organization_id: uuid.UUID,
    workspace_id: uuid.UUID,
) -> tuple[ToolRegistry, ComputerUseSettings]:
    """Return the built-in tools for the guest and the computer-use settings.

    Their results never show values website logins filled into the
    workspace browser.
    """
    # Resolved at call time: tests extend the module's default registry.
    tools = harness_tools.default_tool_registry(guest_of(accessor))
    tools.secrets = WorkspaceLoginSecrets(workspace_id)
    computer_options = await outlast_outage_sync(
        ComputerUseConfigService().get_or_default, organization_id
    )
    return tools, computer_options


async def connect_mcp(
    runtime: McpRuntime,
    setup: TurnSetup,
    accessor: WorkspaceAccessor,
    tools: ToolRegistry,
    prepared: PreparedPluginRuntime,
) -> WorkspaceAccessor:
    """Connect the prepared servers, register their tools, return run access.

    The snapshot was prepared in the sync ORM context exactly once, so setup
    runs no second ORM/decrypt round.
    """
    browser_logins = await outlast_outage_sync(
        setup.plugin_runtime.browser_logins, setup.workspace_id
    )
    await runtime.setup(
        prepared,
        accessor,
        RunScope(
            session_id=setup.session_id,
            turn_id=setup.turn_id,
            runtime_options=dict(setup.computer_options),
            mode=setup.turn["session"].mode,
            owner_id=setup.turn_id,
            user_id="" if setup.user_id is None else str(setup.user_id),
            browser_logins=browser_logins,
        ),
        core_tool_names=tools.names(),
    )
    runtime.register_tools(tools)
    accessor = await runtime.execution_accessor(accessor)
    if setup.agent_name == "computeruse":
        runtime.require_computer_use()
    if runtime.skipped:
        log.warning(
            "mcp_discovery_health",
            session_id=setup.session_id,
            skipped=skips_for_log(runtime.skipped),
        )
    return accessor


def plugin_reloader(
    setup: TurnSetup,
    runtime: McpRuntime,
    tools: ToolRegistry,
    accessor: WorkspaceAccessor,
    catalog: SkillCatalog | None = None,
) -> PluginReloader:
    """Return the reloader that adds and retires plugin servers mid-run.

    Added servers open with the run *runtime* was set up for.
    """
    plugins = setup.plugin_runtime
    source = PluginSource(
        fingerprint=partial(plugins.fingerprint, setup.workspace_id),
        prepare=partial(
            plugins.prepare, setup.workspace_id, setup.turn["organization_id"]
        ),
    )
    return PluginReloader(source, runtime, tools, accessor, catalog)


async def close_mcp(
    runtime: McpRuntime | None,
    reloader: PluginReloader | None,
    finish_recordings: Callable[[], Awaitable[object]],
    session_id: str,
) -> bool:
    """Finish recordings and close the servers; return whether it was clean.

    A cancellation of the closing task itself propagates; an interrupted or
    failed close is logged and reported as unclean.
    """
    try:
        try:
            await finish_recordings()
        finally:
            if reloader is not None:
                await reloader.aclose()
            if runtime is not None:
                await runtime.aclose()
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise
        log.warning("mcp_runtime_close_interrupted", session_id=session_id)
        return False
    except Exception:
        # Cleanup boundary: the run still settles when a server will not close.
        log.warning(
            "mcp_runtime_close_failed",
            session_id=session_id,
            exc_info=True,
            secret_safe=True,
        )
        return False
    return True
