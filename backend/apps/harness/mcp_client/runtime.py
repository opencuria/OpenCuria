"""Run-scoped MCP runtime: snapshot -> connections -> harness tools."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any
from uuid import uuid4

import anyio
import structlog

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.access.environment import ExecutionEnvironmentAccessor
from apps.harness.access.guest import guest_of
from apps.harness.computer_use.desktop import AgentDesktop, runner_binding
from apps.harness.mcp_client.session_host import (
    HostAttachment,
    HostRequest,
    connection_fingerprint,
    session_hosts,
)
from apps.harness.tools.base import Tool, ToolRegistry
from apps.harness.tools.browser_login import BrowserLoginTool, LoginRun
from apps.harness.tools.desktop import DesktopTool
from apps.plugins.services import runtime as plugin_runtime
from apps.plugins.services.runtime_snapshot import (
    EffectivePluginSnapshot,
    PluginMcpServerSnapshot,
    PreparedPluginRuntime,
    WorkspacePluginSnapshot,
)

from .connection import McpServerConnection
from .discovery import McpServerHealthError, McpTool, check_name_collisions
from .scopes import DesktopAgentScopes, DesktopScopeResources, ScopedDesktopTool
from .server_entries import (
    SERVER_FAILURES,
    ServerEntry,
    is_computer_use,
    new_connection,
    open_server_connection,
    record_skip,
    resolve_server_entries,
    skips_for_log,
)
from .stdio import accessor_diagnostics

log = structlog.get_logger(__name__)


def _discard(
    callbacks: list[Callable[[], Awaitable[None]]],
    callback: Callable[[], Awaitable[None]],
) -> None:
    """Remove *callback* by identity if still registered."""
    for index, item in enumerate(callbacks):
        if item is callback:
            del callbacks[index]
            return


@dataclass(frozen=True)
class RunScope:
    """The run whose MCP servers a runtime opens."""

    session_id: str = ""
    turn_id: str = ""
    #: The organization's Computer Use settings (e.g. ``enable_recording``).
    runtime_options: Mapping[str, object] = field(default_factory=dict[str, object])
    #: The run's mode (``build``/``plan``); the built-in server never grants
    #: a looser one.
    mode: str = ""
    #: Desktop lease owner and default turn id; a fresh id when empty.
    owner_id: str = ""
    #: The member who started the run; the built-in server acts for them.
    user_id: str = ""
    #: Website logins are attached: a Linux desktop offers ``browser_login``.
    browser_logins: bool = False


_NO_SCOPE = RunScope()


@dataclass
class RuntimeChange:
    """What a mid-run :meth:`McpRuntime.refresh` changed."""

    added_tools: list[str] = field(default_factory=list[str])
    removed_tools: list[str] = field(default_factory=list[str])
    failed: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    #: Servers that only change with the next message (managed desktop).
    deferred: list[str] = field(default_factory=list[str])
    #: Tools of edited servers that were reopened under the same names.
    restarted_tools: list[str] = field(default_factory=list[str])

    def __bool__(self) -> bool:
        return bool(
            self.added_tools
            or self.removed_tools
            or self.failed
            or self.deferred
            or self.restarted_tools
        )

    def settle_restarts(self) -> None:
        """Report a restarted server's unchanged tool names as restarted only."""
        restarted = set(self.added_tools) & set(self.removed_tools)
        self.restarted_tools = [n for n in self.added_tools if n in restarted]
        self.added_tools = [n for n in self.added_tools if n not in restarted]
        self.removed_tools = [n for n in self.removed_tools if n not in restarted]


@dataclass
class _Opening:
    """What one :meth:`McpRuntime.setup` shares while opening its servers."""

    accessor: WorkspaceAccessor
    snapshot: WorkspacePluginSnapshot
    run_context: dict[str, object]
    owner_id: str
    owner_task: asyncio.Task[Any] | None
    #: Desktop kind of a per-run desktop (Computer Use declared or not).
    desktop_kind: str
    #: Lowercase tool names already claimed (core tools, earlier servers).
    claimed: set[str]
    attachment: HostAttachment | None = None
    kept_entry: ServerEntry | None = None


def _declares_computer_use(snapshot: WorkspacePluginSnapshot, guest: str) -> bool:
    return any(
        is_computer_use(plugin, server)
        for plugin in snapshot.plugins
        for server in plugin.mcp_servers
        if server.resources.desktop is not None and server.runs_on(guest)
    )


def _canceller(task: asyncio.Task[Any] | None) -> Callable[[], None] | None:
    """Return a callback that cancels *task* (the run, on a desktop failure)."""
    if task is None:
        return None

    def cancel() -> None:
        task.cancel()

    return cancel


def _run_context(scope: RunScope, owner_id: str) -> dict[str, object]:
    return {
        "session_id": scope.session_id,
        "turn_id": scope.turn_id or owner_id,
        **dict(scope.runtime_options),
        # The run's mode; the built-in server never grants a looser one.
        "mode": scope.mode,
        "user_id": scope.user_id,
    }


def _exposes_desktop_tool(
    connection: McpServerConnection, desktop: AgentDesktop
) -> bool:
    """Whether *connection* is the healthy Computer Use REPL exposing ``desktop``."""
    policy = connection.policy
    return (
        connection.plugin_slug == "computer-use"
        and connection.server_slug == "cua_repl"
        and connection.healthy
        and connection.agent_desktop is desktop
        and (policy.exposed_tools is None or "desktop" in policy.exposed_tools)
        and "desktop" not in policy.internal_tools
    )


class McpRuntime:
    """Owns one harness run's MCP connections (no cross-workspace pool).

    The chat's Computer Use connection and desktop are borrowed from its kept
    host (:mod:`apps.harness.mcp_client.session_host`) when *session_host*
    is set; the run detaches instead of closing them.
    """

    def __init__(
        self, *, scope_enabled: bool = True, session_host: bool = True
    ) -> None:
        self._stack = AsyncExitStack()
        self.connections: list[McpServerConnection] = []
        self.skipped: list[dict[str, str]] = []
        self.desktop: AgentDesktop | None = None
        self.agent_scopes: DesktopAgentScopes | None = None
        self._scope_enabled = scope_enabled
        self._session_host = session_host
        #: server ID -> version of every server this run attempted to open.
        self._known: dict[uuid.UUID, str] = {}
        #: Live servers added mid-run, one child runtime each, by server ID.
        self._children: dict[uuid.UUID, McpRuntime] = {}
        #: Every child in creation order (live and retired); closed in reverse.
        self._child_order: list[McpRuntime] = []
        #: The run, passed on to servers added mid-run.
        self._scope = _NO_SCOPE
        #: Website logins are attached and the guest has a Linux desktop.
        self._browser_logins = False

    @property
    def holds_desktop(self) -> bool:
        """Whether one of its servers works on the workspace's desktop now."""
        leases = [connection.desktop_lease for connection in self.connections]
        return any(lease is not None and lease.held for lease in leases) or any(
            child.holds_desktop for child in self._child_order
        )

    async def execution_accessor(
        self, accessor: WorkspaceAccessor
    ) -> ExecutionEnvironmentAccessor:
        """Give all three engines the binding before their processes start."""
        if self.desktop is None:
            # A viewer may own the display even without any desktop plugin.
            # Binding discovery neither reserves nor activates a desktop.
            binding = await runner_binding(accessor)
            environment = guest_of(accessor).desktop_environment(binding)
        else:
            environment = self.desktop.environment
        return ExecutionEnvironmentAccessor(accessor, environment)

    async def setup(
        self,
        prepared: PreparedPluginRuntime,
        accessor: WorkspaceAccessor,
        scope: RunScope = _NO_SCOPE,
        *,
        core_tool_names: list[str] | None = None,
    ) -> None:
        """Open connections using the harness's already resolved credentials.

        Individual server failures are logged as health warnings and skipped —
        including servers with duplicate normalized names within their own
        discovery result or collisions with already-kept names (first server
        wins deterministically, the colliding server is closed and skipped).
        With a session id, the Computer Use server and the run's desktop come
        from the chat's kept host unless another run of the chat holds it.
        """
        snapshot = prepared.snapshot
        guest = guest_of(accessor)
        self._scope = scope
        self._known.update(
            {
                server.id: server.updated_at
                for plugin in snapshot.plugins
                for server in plugin.mcp_servers
            }
        )
        computer_use_declared = _declares_computer_use(snapshot, guest.name)
        if self._scope_enabled:
            self.agent_scopes = DesktopAgentScopes(
                partial(
                    _open_desktop_scope,
                    _DesktopScopeRequest(
                        _desktop_only(prepared), accessor, scope, core_tool_names
                    ),
                )
            )
        keep = self._session_host and bool(scope.session_id)
        if keep and not computer_use_declared:
            # Computer Use was removed from the workspace: drop the kept REPL.
            await session_hosts.close_idle(scope.session_id, reason="server_removed")
        if not snapshot.plugins:
            return
        if self._scope_enabled:
            # A server that opens while the runner is away is missing all run
            # long. What the runner refuses shows where it is needed.
            with suppress(RuntimeError):
                await runner_binding(accessor)
        owner_id = scope.owner_id or str(uuid4())
        opening = _Opening(
            accessor=accessor,
            snapshot=snapshot,
            run_context=_run_context(scope, owner_id),
            owner_id=owner_id,
            owner_task=asyncio.current_task(),
            desktop_kind="computeruse" if computer_use_declared else "mcp",
            claimed={str(name).strip().lower() for name in (core_tool_names or [])},
        )
        await self._stack.__aenter__()
        try:
            entries = resolve_server_entries(prepared, guest.name, self.skipped)
            if keep:
                entries = await self._attach_kept(entries, opening)
            for entry in entries:
                await self._add_entry(entry, opening)
            self._browser_logins = scope.browser_logins and guest.x11_desktop
            if self.skipped:
                log.warning(
                    "mcp_discovery_health",
                    skipped=skips_for_log(self.skipped),
                    servers=len(self.connections),
                )
        except BaseException:
            await self._unwind_setup()
            raise

    async def _unwind_setup(self) -> None:
        """Close what a failed setup opened; the setup failure stays the outcome."""
        try:
            await self._stack.aclose()
        except Exception:
            # Unwind boundary: the caller re-raises the original failure.
            log.warning(
                "mcp_runtime_setup_unwind_failed", exc_info=True, secret_safe=True
            )
        self.connections = []

    async def _attach_kept(
        self, entries: list[ServerEntry], opening: _Opening
    ) -> list[ServerEntry]:
        """Borrow the chat's kept Computer Use host; return the entries to open.

        A failed host skips its server; a busy one (another run of the chat)
        leaves it to the per-run path.
        """
        kept_entry = next(
            (
                entry
                for entry in entries
                if entry.server.resources.desktop is not None
                and is_computer_use(entry.plugin, entry.server)
            ),
            None,
        )
        if kept_entry is None:
            return entries
        try:
            attachment = await self._attach_host(kept_entry, opening)
        except SERVER_FAILURES as exc:
            record_skip(
                self.skipped,
                plugin=kept_entry.plugin.slug,
                server=kept_entry.server.slug,
                error=exc,
            )
            return [entry for entry in entries if entry is not kept_entry]
        if attachment is not None:
            opening.attachment = attachment
            opening.kept_entry = kept_entry
            self.desktop = attachment.host.desktop
            # Detach only after every per-run connection has closed.
            self._stack.push_async_callback(attachment.detach)
        return entries

    async def _add_entry(self, entry: ServerEntry, opening: _Opening) -> None:
        """Open (or borrow) one server's connection and admit its tools."""
        kept = entry is opening.kept_entry
        if kept and opening.attachment is not None:
            connection = opening.attachment.host.connection
        else:
            connection = await self._open_per_run(entry, opening)
            if connection is None:
                return
        tools = self._admitted_tools(connection, entry, opening)
        if tools is None:
            if not kept:
                connection.healthy = False
                await connection.aclose()
            return
        connection.harness_tools = tools
        desktop = connection.agent_desktop
        if desktop is not None and not kept:
            stop_work = connection.stop_desktop_work
            desktop.before_stop.append(stop_work)
            if opening.attachment is not None:
                # The kept desktop outlives this run's connections.
                self._stack.callback(_discard, desktop.before_stop, stop_work)
        self.connections.append(connection)
        if not kept:
            self._stack.push_async_callback(connection.aclose)
        opening.claimed.update(tool.name.strip().lower() for tool in tools)

    async def _open_per_run(
        self, entry: ServerEntry, opening: _Opening
    ) -> McpServerConnection | None:
        """Open a run-owned connection; None when the server was skipped."""
        plugin, server = entry.plugin, entry.server
        connection = new_connection(
            entry,
            workspace_id=opening.snapshot.workspace_id,
            organization_id=opening.snapshot.organization_id,
            run_context=opening.run_context,
        )
        desktop = server.resources.desktop
        if desktop is not None:
            agent_desktop = await self._run_desktop(opening)
            connection.agent_desktop = agent_desktop
            connection.desktop_lease = agent_desktop.lease
            connection.desktop_activation = desktop.activation
        try:
            await open_server_connection(connection, server, opening.accessor)
        except plugin_runtime.PluginCredentialConfigError:
            raise
        except SERVER_FAILURES as exc:
            connection.healthy = False
            log.warning(
                "mcp_server_setup_skipped",
                plugin=plugin.slug,
                server=server.slug,
                transport=(server.transport or "").strip().lower(),
                error_type=type(exc).__name__,
                diagnostics=accessor_diagnostics(opening.accessor),
            )
            record_skip(self.skipped, plugin=plugin.slug, server=server.slug, error=exc)
            await connection.aclose()
            return None
        return connection

    async def _run_desktop(self, opening: _Opening) -> AgentDesktop:
        """Return the run's desktop, reserving it on first use."""
        if self.desktop is not None:
            return self.desktop
        self.desktop = AgentDesktop(
            opening.accessor,
            opening.owner_id,
            on_failure=_canceller(opening.owner_task),
            kind=opening.desktop_kind,
        )
        # Registered before connections: release the display only after all
        # SDK scopes and processes are closed.
        self._stack.push_async_callback(self.desktop.aclose)
        await self.desktop.prepare()
        return self.desktop

    def _admitted_tools(
        self, connection: McpServerConnection, entry: ServerEntry, opening: _Opening
    ) -> list[McpTool] | None:
        """Return the server's tools, or None when they are unusable (skipped).

        A tool contract missing from discovery or a colliding name skips the
        server.

        This server's names are checked together before any is registered,
        and against core tools and kept servers. Deterministic: the first
        server that claimed a name wins; this also rejects aliases created
        by name normalization within one server. A kept connection stays
        open for the chat's next run.
        """
        try:
            tools = self._tools_for_connection(connection)
            check_name_collisions(
                [tool.name for tool in tools], existing=sorted(opening.claimed)
            )
        except McpServerHealthError:
            record_skip(
                self.skipped,
                plugin=entry.plugin.slug,
                server=entry.server.slug,
                error=McpServerHealthError("MCP tool name collision; server skipped"),
            )
            return None
        return tools

    async def _attach_host(
        self, entry: ServerEntry, opening: _Opening
    ) -> HostAttachment | None:
        """Borrow the chat's kept Computer Use host, starting one if needed."""
        server = entry.server
        connection = new_connection(
            entry,
            workspace_id=opening.snapshot.workspace_id,
            organization_id=opening.snapshot.organization_id,
            run_context=opening.run_context,
        )
        if server.resources.desktop is not None:
            connection.desktop_activation = server.resources.desktop.activation
        fingerprint = connection_fingerprint(
            connection,
            server_version=server.updated_at,
            runtime_artifact=dict(server.runtime_artifact or {}),
        )

        async def open_connection(kept: McpServerConnection) -> None:
            await open_server_connection(kept, server, opening.accessor)
            # A broken tool contract must not be kept for later runs.
            kept.model_tools()

        return await session_hosts.attach(
            HostRequest(
                session_id=self._scope.session_id,
                workspace_id=str(opening.snapshot.workspace_id),
                connection=connection,
                fingerprint=fingerprint,
                accessor=opening.accessor,
                open_connection=open_connection,
                run_context=opening.run_context,
                recording_owner=opening.owner_id,
                task=opening.owner_task,
            )
        )

    def _connection_for(self, server_id: uuid.UUID) -> McpServerConnection | None:
        """Return the live (not retired) connection of *server_id*, if any."""
        for connection in self.connections:
            if connection.server_id == server_id and connection.healthy:
                return connection
        child = self._children.get(server_id)
        return child.connections[0] if child and child.connections else None

    async def refresh(
        self,
        prepared: PreparedPluginRuntime,
        accessor: WorkspaceAccessor,
        registry: ToolRegistry,
    ) -> RuntimeChange:
        """Apply plugin changes made while the run is going.

        Servers that are new or changed (by ``updated_at``) are opened and
        their tools registered in *registry*; servers that disappeared are
        retired: their tools are unregistered at once, their connections
        close with the run. Connections nest anyio cancel scopes in the run's
        task and must close in reverse opening order, so none is closed out
        of order mid-run. Each server is attempted once per version, so a
        broken server is not retried every step. Managed desktop servers keep
        their state until the next message.
        """
        change = RuntimeChange()
        desired = {
            server.id: (plugin, server)
            for plugin in prepared.snapshot.plugins
            for server in plugin.mcp_servers
        }
        self._retire_changed(desired, registry, change)
        for server_id, (plugin, server) in desired.items():
            if server_id in self._known:
                continue
            if server.resources.desktop is not None:
                change.deferred.append(server.name)
                continue
            self._known[server_id] = server.updated_at
            delta = replace(
                prepared,
                snapshot=replace(
                    prepared.snapshot,
                    plugins=(replace(plugin, mcp_servers=(server,)),),
                ),
            )
            await self._add_child(delta, accessor, registry, change)
        change.settle_restarts()
        if change:
            log.info(
                "mcp_runtime_refreshed",
                added=len(change.added_tools),
                removed=len(change.removed_tools),
                failed=skips_for_log(change.failed),
                deferred=change.deferred,
            )
        return change

    def _retire_changed(
        self,
        desired: Mapping[
            uuid.UUID, tuple[EffectivePluginSnapshot, PluginMcpServerSnapshot]
        ],
        registry: ToolRegistry,
        change: RuntimeChange,
    ) -> None:
        """Unregister the tools of servers that were removed or edited."""
        for server_id, version in list(self._known.items()):
            entry = desired.get(server_id)
            if entry is not None and entry[1].updated_at == version:
                continue
            connection = self._connection_for(server_id)
            if connection is not None and connection.agent_desktop is not None:
                change.deferred.append(connection.server_name)
                continue
            if connection is not None:
                for tool in connection.harness_tools:
                    if registry.unregister(tool.name) is not None:
                        change.removed_tools.append(tool.name)
                # Retired: never registered again, closed with the run.
                connection.healthy = False
            self._children.pop(server_id, None)
            del self._known[server_id]

    async def _add_child(
        self,
        delta: PreparedPluginRuntime,
        accessor: WorkspaceAccessor,
        registry: ToolRegistry,
        change: RuntimeChange,
    ) -> None:
        """Open the one server of *delta* in a child runtime; register its tools."""
        plugin = delta.snapshot.plugins[0]
        server = plugin.mcp_servers[0]
        child = McpRuntime(scope_enabled=False, session_host=False)
        try:
            await child.setup(
                delta,
                accessor,
                replace(self._scope, owner_id=""),
                core_tool_names=registry.names(),
            )
        except SERVER_FAILURES as exc:
            # Includes PluginCredentialConfigError (a ValueError): reported to
            # the model as a server that did not start.
            record_skip(
                change.failed, plugin=plugin.slug, server=server.slug, error=exc
            )
            await child.aclose()
            return
        change.failed.extend(child.skipped)
        if not child.connections:
            await child.aclose()
            return
        self._children[server.id] = child
        self._child_order.append(child)
        change.added_tools.extend(child.register_tools(registry))

    @staticmethod
    def _tools_for_connection(connection: McpServerConnection) -> list[McpTool]:
        """Wrap discovered tools of one connection as harness tools."""
        return [McpTool(item, connection) for item in connection.model_tools()]

    def register_tools(self, registry: ToolRegistry) -> list[str]:
        """Register discovered MCP tools into a run-local registry."""
        names: list[str] = []
        for connection in self.connections:
            if not connection.healthy:
                continue
            for tool in connection.harness_tools:
                registered: Tool[Any] = tool
                if (
                    connection.agent_desktop is not None
                    and self.agent_scopes is not None
                ):
                    registered = ScopedDesktopTool(tool, self.agent_scopes)
                registry.register(registered)
                names.append(registered.name)
        desktop = self.desktop
        if desktop is not None and any(
            _exposes_desktop_tool(connection, desktop)
            for connection in self.connections
        ):
            names.append(self._register_desktop_tool(registry, desktop))
        if desktop is not None and self._browser_logins:
            names.append(self._register_scoped(registry, self._login_tool(desktop)))
        return names

    def _login_tool(self, desktop: AgentDesktop) -> BrowserLoginTool:
        return BrowserLoginTool(
            desktop,
            LoginRun(chat_id=self._scope.session_id, user_id=self._scope.user_id),
        )

    def _register_scoped(self, registry: ToolRegistry, tool: Tool[Any]) -> str:
        """Register a desktop tool; child agents get their own desktop's."""
        if tool.name in registry.names():
            raise McpServerHealthError(f"Tool name collision: {tool.name}")
        registry.register(
            ScopedDesktopTool(tool, self.agent_scopes)
            if self.agent_scopes is not None
            else tool
        )
        return tool.name

    def _register_desktop_tool(
        self, registry: ToolRegistry, desktop: AgentDesktop
    ) -> str:
        tool = DesktopTool(desktop)
        if tool.name in registry.names():
            raise McpServerHealthError("Desktop tool name collision")
        registry.register(
            ScopedDesktopTool(tool, self.agent_scopes)
            if self.agent_scopes is not None
            else tool
        )
        return tool.name

    async def finish(self) -> list[str]:
        """Finalize runtime effects and return only confirmed recording paths."""
        if self.agent_scopes is not None:
            await self.agent_scopes.aclose()
        for connection in self.connections:
            await connection.finish()
        for child in self._child_order:
            await child.finish()
        paths = [
            connection.recording_path
            for connection in self.connections
            if connection.recording_path
        ]
        if self.desktop is not None:
            paths.extend(await self.desktop.finish())
        if self.agent_scopes is not None:
            paths.extend(self.agent_scopes.recordings)
        return list(dict.fromkeys(paths))

    def require_computer_use(self) -> None:
        """Fail an explicitly requested specialist before calling its model."""
        if not any(
            c.plugin_slug == "computer-use" and c.healthy for c in self.connections
        ):
            raise McpServerHealthError(
                "Computer Use is unavailable. Activate the Computer Use plugin "
                "in this workspace and check its runtime health."
            )

    async def close_children(self) -> None:
        """Close servers added mid-run, newest first.

        Runs in the task that opened them; see
        :class:`apps.harness.mcp_client.reload.PluginReloader`.
        """
        children, self._child_order = self._child_order, []
        self._children = {}
        for child in reversed(children):
            await child.aclose()

    async def aclose(self) -> None:
        """Close all connections (idempotent, never raises).

        Plaintexts live on the :class:`PreparedPluginRuntime` owned by
        the caller (harness run scope), not on this runtime: connections
        (rendered env/headers) are closed here, and the caller's
        ``PreparedPluginRuntime`` drops out of scope with the run.
        """
        try:
            try:
                if self.agent_scopes is not None:
                    await self.agent_scopes.aclose()
            finally:
                await self.close_children()
                await self._stack.aclose()
        except Exception:
            # Teardown boundary: closing the run's servers never raises.
            log.warning("mcp_runtime_close_failed", exc_info=True, secret_safe=True)
        finally:
            self.connections = []


def _desktop_only(prepared: PreparedPluginRuntime) -> PreparedPluginRuntime:
    """Select child desktop servers while retaining the resolved credential snapshot."""
    plugins = tuple(
        replace(
            plugin,
            mcp_servers=tuple(
                server
                for server in plugin.mcp_servers
                if server.resources.desktop is not None
            ),
        )
        for plugin in prepared.snapshot.plugins
        if any(server.resources.desktop is not None for server in plugin.mcp_servers)
    )
    return replace(prepared, snapshot=replace(prepared.snapshot, plugins=plugins))


@dataclass(frozen=True)
class _DesktopScopeRequest:
    """What a native child agent's desktop runtime opens."""

    prepared: PreparedPluginRuntime
    accessor: WorkspaceAccessor
    scope: RunScope
    core_tool_names: list[str] | None


@asynccontextmanager
async def _open_desktop_scope(
    request: _DesktopScopeRequest,
) -> AsyncGenerator[DesktopScopeResources, None]:
    """Compose one child runtime and tear it down in the task that opened it.

    ``setup`` leaves the SDK sessions' cancel scopes entered in this task, and
    anyio exits scopes strictly in reverse order. Only finalization, which
    exits no scope, is shielded so that a cancelled actor still confirms its
    recordings. ``aclose`` then unwinds the SDK scopes with no scope stacked
    on top of them; the release RPCs it runs shield themselves.
    """
    runtime = McpRuntime(scope_enabled=False, session_host=False)
    resources = DesktopScopeResources(ToolRegistry())
    try:
        await runtime.setup(
            request.prepared,
            request.accessor,
            replace(request.scope, owner_id=str(uuid4())),
            core_tool_names=request.core_tool_names,
        )
        runtime.register_tools(resources.tools)
        yield resources
    finally:
        try:
            with anyio.CancelScope(shield=True):
                resources.recordings.extend(await runtime.finish())
        finally:
            await runtime.aclose()
