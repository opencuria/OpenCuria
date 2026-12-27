"""OpenCuria tools exposed to the Claude CLI through in-process MCP servers."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from claude_agent_sdk import AgentDefinition as SdkAgentDefinition
from claude_agent_sdk import (
    ClaudeSDKClient,
    HookMatcher,
    PermissionResult,
    PermissionResultDeny,
    SdkMcpTool,
    ToolPermissionContext,
)
from claude_agent_sdk import tool as sdk_tool
from claude_agent_sdk.types import HookEvent
from typing_extensions import override

from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent, list_agents
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts.engine import RunOptions
from apps.harness.media.context import mcp_content_blocks
from apps.harness.permissions.vocabulary import EXTENSION_TOOLS
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import ToolSchema
from apps.harness.redaction import redact_text
from apps.harness.tools.base import (
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
)
from common import stream_diagnostics

from .engine_base import ClaudeEngineBase
from .hooks import ClaudeToolHooks
from .mcp_bridge import mcp_attachment_content
from .policy import (
    ToolScope,
    native_tools_for_claude,
    original_name,
    tool_schemas_for_claude,
)
from .runtime_state import MAX_MANAGED_PROMPT_BYTES
from .sdk_internals import add_sdk_server, set_mcp_servers
from .sdk_server import DynamicSdkServer
from .servers import (
    PLUGIN_SERVER_NAME,
    SERVER_NAME,
    claude_code_call_id,
    managed_wire_name,
    mcp_request_metadata,
)

log = structlog.get_logger(__name__)

#: An in-process MCP tool handler: arguments in, MCP result out.
McpHandler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
#: How long a plugin server may take to connect after it was (re)added.
PLUGIN_SERVER_CONNECT_SECONDS = 15.0


class ClaudeToolSurface(ClaudeEngineBase):
    """Tools, MCP servers, hooks and permission callbacks of :class:`ClaudeEngine`."""

    def _schemas(
        self, agent: AgentDefinition, mode: str, depth: int, max_depth: int
    ) -> list[dict[str, Any]]:
        """Return only tools executed through the OpenCuria registry."""
        eligible = ToolRegistry()
        for tool in self.tools.list():
            name = (tool.name or "").strip().lower()
            permission_key = (tool.permission_key or name).strip().lower()
            if name == "task" or (agent.name == "explore" and name.startswith("mcp_")):
                continue
            if (
                name in EXTENSION_TOOLS
                or name.startswith(("process_", "mcp_"))
                or permission_key.startswith("mcp_")
            ):
                eligible.register(tool)
        return tool_schemas_for_claude(
            ToolScope(
                tools=eligible,
                agent=agent,
                evaluator=self.evaluator,
                mode=mode,
                depth=depth,
                max_depth=max_depth,
            )
        )

    def _bridge_schemas_for_sdk(
        self, schemas: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Use source names when safe; otherwise preserve registry aliases."""
        registry_names = {tool.name.strip().lower() for tool in self.tools.list()}
        raw_by_name = {
            tool.name.strip().lower(): tool
            for tool in self.tools.list()
            if original_name(tool)
        }
        original_counts: dict[str, int] = {}
        for tool in raw_by_name.values():
            original = original_name(tool).strip().lower()
            original_counts[original] = original_counts.get(original, 0) + 1

        result: list[dict[str, Any]] = []
        for schema in schemas:
            name = str(schema.get("name") or "")
            registered = raw_by_name.get(name.lower())
            original = original_name(registered) if registered is not None else ""
            if (
                original
                and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", original)
                and original_counts.get(original.lower()) == 1
                and original.lower() not in registry_names
            ):
                result.append({**schema, "name": original})
            else:
                result.append(dict(schema))
        return result

    def _prompt_tools(self, schemas: list[dict[str, Any]]) -> list[ToolSchema]:
        """Describe only OpenCuria MCP tools; native contracts belong to the CLI."""
        return [
            ToolSchema(
                name=f"mcp__opencuria__{item['name']}",
                description=str(item.get("description") or item["name"]),
                parameters=dict(item.get("input_schema") or {}),
            )
            for item in schemas
        ]

    def _sdk_tools(
        self, schemas: list[dict[str, Any]], server: str = SERVER_NAME
    ) -> list[SdkMcpTool[Any]]:
        """Return SDK tool definitions of registry tools, by their wire names."""
        definitions: list[SdkMcpTool[Any]] = []
        wire_schemas = self._bridge_schemas_for_sdk(schemas)
        self.wire_to_registry = {}
        seen_wire_names: set[str] = set()
        for wire_schema in wire_schemas:
            wire_name = str(wire_schema["name"])
            registry_name = wire_name
            try:
                registry_name = self.tools.get(wire_name).name
            except KeyError:
                sources = [
                    item
                    for item in self.tools.list()
                    if original_name(item) == wire_name
                ]
                if len(sources) == 1:
                    registry_name = sources[0].name
            normalized_wire_name = wire_name.lower()
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", wire_name)
                or normalized_wire_name in seen_wire_names
            ):
                raise ValueError("OpenCuria tool names are not unique MCP identifiers")
            seen_wire_names.add(normalized_wire_name)
            self.wire_to_registry[wire_name] = registry_name
            definitions.append(
                sdk_tool(
                    wire_name,
                    str(wire_schema.get("description") or wire_name),
                    wire_schema.get("input_schema") or {"type": "object"},
                )(self._counted(self._mcp_handler(registry_name), server))
            )
        return definitions

    def _counted(self, handler: McpHandler, server: str) -> McpHandler:
        """Track calls per server and apply plugin changes before replying.

        A call that changed the workspace's plugins (e.g. ``plugin_create``)
        publishes their tools before its result reaches the CLI, so the next
        model request of the same turn already offers them.
        """

        async def handle(arguments: dict[str, Any]) -> dict[str, Any]:
            self._sdk_calls_in_flight[server] = (
                self._sdk_calls_in_flight.get(server, 0) + 1
            )
            try:
                result = await handler(arguments)
            finally:
                self._sdk_calls_in_flight[server] -= 1
            note = await self._apply_plugin_changes(server)
            if note:
                content = list(result.get("content") or [])
                note_block = {"type": "text", "text": note}
                result = {**result, "content": [*content, note_block]}
            return result

        return handle

    async def _apply_plugin_changes(self, calling_server: str) -> str:
        """Pick up plugin changes; return a note for the model, if any."""
        options = self._options
        if options is None or options.refresh_plugins is None or self._client is None:
            return ""
        try:
            change = await options.refresh_plugins()
        except Exception:
            log.warning("claude_plugin_refresh_failed", exc_info=True, secret_safe=True)
            return ""
        if change and change.tools_changed:
            self._plugin_tools_pending = True
        if self._plugin_tools_pending:
            await self._publish_plugin_tools(calling_server)
        return change.message(self._claude_tool_name) if change else ""

    def _serve_pending_tool(self, schemas: list[dict[str, Any]]) -> None:
        """Offer the tool of the call the CLI continues with where it was.

        The CLI gives up a turn whose deferred call names a tool it does not
        know. One that is gone is offered as a stub: policy refuses the call.
        """
        wire = self._resumed.pending.wire if self._resumed is not None else ""
        name = managed_wire_name(wire)
        if name is None:
            return
        served = self._sdk_server
        plugin = wire == f"mcp__{PLUGIN_SERVER_NAME}__{name}"
        if plugin:
            served = self._plugin_server = DynamicSdkServer(PLUGIN_SERVER_NAME)
        elif name in served.tool_names:
            return
        definitions = self._sdk_tools(schemas, served.name)
        offered = [item for item in definitions if item.name == name]
        gone = sdk_tool(name, "No longer available", {"type": "object"})(self._gone)
        served.set_tools(
            (offered or [gone]) if plugin else [*definitions, gone],
        )
        if plugin:
            self._sdk_server_tools[PLUGIN_SERVER_NAME] = {}

    async def _gone(self, _arguments: dict[str, Any]) -> dict[str, Any]:
        """Answer a call of a tool that was removed while its turn moved."""
        return self._mcp_error("This tool is no longer available")

    def _with_pending_tool(self, names: list[str]) -> list[str]:
        """Add the native tool of the call the CLI continues with."""
        wire = self._resumed.pending.wire if self._resumed is not None else ""
        if not wire or wire in names or managed_wire_name(wire) is not None:
            return names
        return [*names, wire]

    def _claude_tool_name(self, registry_name: str) -> str:
        """Return the name Claude Code knows a registry tool by."""
        for server, names in self._sdk_server_tools.items():
            wire = names.get(registry_name)
            if wire:
                return f"mcp__{server}__{wire}"
        return registry_name

    async def _publish_plugin_tools(self, calling_server: str) -> None:
        """Offer tools added mid-run on the plugin server and refresh it.

        The CLI re-reads a server's tools only when the server is (re)added
        through the ``mcp_set_servers`` control request; re-adding cuts calls
        in flight on that server, so it waits while any is running. Tools
        known at the start stay on ``opencuria``; removed ones answer with an
        error there. Uses control internals of the pinned SDK
        (``catalog.SDK_VERSION``), covered by a real-CLI test.
        """
        if self._sdk_calls_in_flight.get(PLUGIN_SERVER_NAME, 0) or (
            calling_server == PLUGIN_SERVER_NAME
        ):
            return
        agent, options, client = self._agent, self._options, self._client
        if agent is None or options is None or client is None:
            return
        self._plugin_tools_pending = False
        schemas = self._schemas(
            agent,
            self._mode,
            max(0, int(options.depth or 0)),
            options.max_depth if options.max_depth > 0 else DEFAULT_MAX_DEPTH,
        )
        fixed = set(self._sdk_server.tool_names)
        definitions = [
            definition
            for definition in self._sdk_tools(
                self._bridge_schemas_for_sdk(schemas), PLUGIN_SERVER_NAME
            )
            if definition.name not in fixed
        ]
        self._sdk_server_tools[PLUGIN_SERVER_NAME] = {
            self.wire_to_registry[definition.name]: definition.name
            for definition in definitions
        }
        registered = self._plugin_server is not None
        if self._plugin_server is None:
            if not definitions:
                return
            self._plugin_server = DynamicSdkServer(PLUGIN_SERVER_NAME)
            add_sdk_server(
                client, PLUGIN_SERVER_NAME, self._plugin_server.config["instance"]
            )
        if not self._plugin_server.set_tools(definitions) and registered:
            return
        servers: dict[str, dict[str, Any]] = {
            SERVER_NAME: {"type": "sdk", "name": SERVER_NAME}
        }
        try:
            if registered:
                await set_mcp_servers(client, servers)
            if definitions:
                servers[PLUGIN_SERVER_NAME] = {
                    "type": "sdk",
                    "name": PLUGIN_SERVER_NAME,
                }
                await set_mcp_servers(client, servers)
                await self._await_plugin_server(client)
            log.info("claude_plugin_tools_published", tools=len(definitions))
        except Exception:
            # Publishing is best effort: the run keeps its known tools.
            log.warning(
                "claude_plugin_tools_publish_failed", exc_info=True, secret_safe=True
            )

    async def _await_plugin_server(self, client: ClaudeSDKClient) -> None:
        """Wait until the CLI finished connecting the plugin server."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PLUGIN_SERVER_CONNECT_SECONDS
        while loop.time() < deadline:
            status = await client.get_mcp_status()
            state = next(
                (
                    entry.get("status")
                    for entry in status.get("mcpServers", [])
                    if entry.get("name") == PLUGIN_SERVER_NAME
                ),
                "pending",
            )
            if state != "pending":
                return
            await asyncio.sleep(0.1)

    @override
    async def native_pre_tool(
        self,
        call_id: str,
        source_tool: str,
        *,
        arguments: dict[str, Any] | None = None,
    ) -> None:
        """Record a bounded before-image once before an allowed native edit."""
        if call_id in self._native_file_snapshots:
            return
        raw_arguments = arguments or self.tool_arguments.get(call_id, {})
        snapshot = await self._native_file_change_tracker.capture_before(
            source_tool, raw_arguments
        )
        if snapshot is not None:
            self._native_file_snapshots[call_id] = snapshot

    @override
    def clear_native_snapshot(self, call_id: str) -> None:
        """Discard a pre-edit snapshot after failure or an abandoned call."""
        self._native_file_snapshots.pop(call_id, None)

    @override
    async def _native_post_tool(self, call_id: str, state: dict[str, Any]) -> None:
        """Emit the existing patch event for a successful native file change."""
        before = self._native_file_snapshots.pop(call_id, None)
        if before is None:
            return
        after = await self._native_file_change_tracker.capture(before.path)
        if after is None or after.text == before.text:
            return
        change = {
            "path": before.path,
            "unified_diff": self._native_file_change_tracker.diff_text(before, after),
        }
        if not change["unified_diff"]:
            return
        await self.publish(
            {
                "type": "patch",
                "step": state.get("step"),
                "call_id": call_id,
                "tool": state.get("tool", ""),
                "title": f"Patch {change['path']}",
                "path": change["path"],
                "unified_diff": change["unified_diff"],
            },
            parent_tool_use_id=state.get("parent_tool_use_id"),
        )

    async def _ensure_attachment_dir(self, path: str) -> None:
        """Prepare only a contained subdirectory below this run's state root."""
        if (
            not self._managed_root
            or not path.startswith(f"{self._managed_root}/")
            or path == self._managed_root
        ):
            raise ValueError("Claude attachment directory escaped its run root")
        await self._runtime_state.ensure_managed_dir(path)

    def _mcp_handler(self, name: str) -> McpHandler:
        """Return the in-process MCP handler that runs registry tool *name*."""

        async def handle(arguments: dict[str, Any]) -> dict[str, Any]:
            return await self._run_mcp_tool(name, arguments)

        return handle

    async def _run_mcp_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Run one hook-approved managed MCP call through the registry."""
        options, agent, bridge = self._options, self._agent, self._bridge
        if options is None or agent is None or bridge is None:
            return self._mcp_error("Claude tool call is outside an active run")
        # Tool calls from separate turns may have identical arguments;
        # SDK metadata is the primary correlation mechanism. The FIFO
        # fallback is safe only when the SDK omits that correlation key.
        # A supplied identity is authoritative. An invalid, duplicated, or
        # mismatched identity must never consume another call via FIFO.
        extra = mcp_request_metadata()
        call_id = bridge.take_mcp_call(
            name,
            arguments,
            preferred_call_id=str(
                extra.get("tool_use_id") or claude_code_call_id(extra)
            ),
        )
        if not call_id:
            return self._mcp_error("Tool call was not approved by OpenCuria")
        state = self.tool_events.get(call_id)
        if state is None:
            return self._mcp_error("Authorized tool call is no longer active")
        answer = self._hook_answers.pop(call_id, None)
        if answer is not None:
            return answer
        context = self._tool_context(options, agent, call_id, state)
        try:
            return await self._execute_tool(name, arguments, context, call_id, state)
        except asyncio.CancelledError:
            self.tool_results.pop(call_id, None)
            await self.finish_tool_error(
                call_id,
                "Tool execution was interrupted",
                parent_id=state.get("parent_tool_use_id"),
            )
            raise

    @override
    async def ask_in_hook(self, call_id: str, *, repeated: bool) -> None:
        options, agent = self._options, self._agent
        if options is None or agent is None:
            raise RuntimeError("Claude tool call is outside an active run")
        state = self.tool_events[call_id]
        context = self._tool_context(options, agent, call_id, state)
        context.repeated = repeated
        self._hook_answers[call_id] = await self._execute_tool(
            state["registry_tool"],
            self.tool_arguments[call_id],
            context,
            call_id,
            state,
        )

    async def _execute_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: ToolContext,
        call_id: str,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        """Run a registry tool; a failure becomes an error result for the model.

        A ToolError is the model-visible channel (routine, not logged); anything
        else is logged without its text, which may quote workspace output or
        file content.
        """
        try:
            result = await self.tools.execute(name, arguments, context)
        except Exception as exc:
            if not isinstance(exc, ToolError):
                log.warning(
                    "claude_tool_execution_failed",
                    tool=name,
                    exc_info=True,
                    secret_safe=True,
                )
            return self._tool_failure(call_id, exc)
        return await self._mcp_success(call_id, state, result)

    def _tool_context(
        self,
        options: RunOptions,
        agent: AgentDefinition,
        call_id: str,
        state: dict[str, Any],
    ) -> ToolContext:
        """Build the registry context of one approved call."""
        try:
            tool_agent = get_agent(str(state.get("agent_name") or agent.name))
        except KeyError:
            tool_agent = agent
        parent = state.get("parent_tool_use_id")
        return ToolContext(
            session_id=options.session_id or "session",
            workspace_id=options.workspace_id or self.accessor.workspace_id,
            accessor=self.accessor,
            agent_name=tool_agent.name,
            directory=self.cwd,
            depth=int(state.get("depth", options.depth)),
            max_depth=options.max_depth or DEFAULT_MAX_DEPTH,
            model=self._model,
            registry=self.tools,
            run_subagent=options.run_subagent,
            call_id=self.public_id(call_id),
            on_question=options.on_question,
            question_timeout=options.question_timeout,
            agent_scope=f"claude:{parent}" if parent else "",
        )

    def _tool_failure(self, call_id: str, exc: Exception) -> dict[str, Any]:
        """Record a raised tool error; return the MCP error result for the CLI."""
        content = exc.content if isinstance(exc, ToolError) else None
        message = str(exc) if content is not None else "OpenCuria tool execution failed"
        self.tool_results[call_id] = ToolResult(
            output=message, metadata={"is_error": True}
        )
        return {
            "content": (
                mcp_content_blocks(content)
                if content is not None
                else [{"type": "text", "text": message}]
            ),
            "is_error": True,
        }

    async def _mcp_success(
        self, call_id: str, state: dict[str, Any], result: ToolResult
    ) -> dict[str, Any]:
        """Record a tool result; return its MCP content (text and media)."""
        self.tool_results[call_id] = result
        state["tool_result_metadata"] = dict(result.metadata)
        if result.metadata.get("is_error"):
            return {
                "content": [{"type": "text", "text": result.output[:4000]}],
                "is_error": True,
            }
        if result.content is not None and not result.truncated:
            return {"content": mcp_content_blocks(result.content), "is_error": False}
        content: list[dict[str, Any]] = []
        if result.output:
            content.append({"type": "text", "text": result.output})
        try:
            content.extend(
                await mcp_attachment_content(
                    result.attachments,
                    accessor=self.accessor,
                    managed_root=self._managed_root,
                    ensure_directory=self._ensure_attachment_dir,
                )
            )
        except (ValueError, RuntimeError):
            return self._mcp_error("MCP media attachment was invalid or oversized")
        return {
            "content": content or [{"type": "text", "text": "Tool completed."}],
            "is_error": False,
        }

    @override
    def _safe_error_text(self, error: object, *, limit: int = 4000) -> str:
        """Return bounded, redacted error text safe for UI/model events."""
        text = redact_text(str(error or "Claude run failed"))
        for secret in self.auth_env.values():
            if len(secret) >= 4:
                text = text.replace(secret, "[redacted]")
        text = stream_diagnostics.sanitize_stderr_excerpt(
            text.encode("utf-8", errors="replace")
        )
        return text[:limit] or "Claude run failed"

    def _mcp_error(self, message: str) -> dict[str, Any]:
        return {
            "content": [{"type": "text", "text": self._safe_error_text(message)}],
            "is_error": True,
        }

    async def _agent_definitions(self) -> dict[str, SdkAgentDefinition]:
        """Give SDK children their own scoped tools and the project/run context."""
        definitions: dict[str, SdkAgentDefinition] = {}
        options = self._options or RunOptions()
        for child in list_agents(mode="subagent"):
            if child.name == "computeruse":
                continue
            depth = options.depth + 1
            native = native_tools_for_claude(
                ToolScope(
                    tools=self.tools,
                    agent=child,
                    evaluator=self.evaluator,
                    mode=self._mode,
                    depth=depth,
                    max_depth=options.max_depth,
                    selected_skills=sorted(self.managed_skill_names),
                )
            )
            schemas = self._bridge_schemas_for_sdk(
                self._schemas(child, self._mode, depth, options.max_depth)
            )
            system = opencuria_context(child, guest_of(self.accessor))
            if len(system.encode()) > MAX_MANAGED_PROMPT_BYTES:
                raise ValueError("Claude child prompt exceeds the managed size limit")
            definitions[child.name] = SdkAgentDefinition(
                description=child.description,
                prompt=system,
                tools=native + [item.name for item in self._prompt_tools(schemas)],
                mcpServers=["opencuria"] if schemas else [],
                permissionMode="default",
                model="inherit",
            )
        return definitions

    def _permission_hooks(self) -> dict[HookEvent, list[HookMatcher]]:
        """Build the permission and subagent lifecycle hooks of this run."""
        if self._bridge is None:
            raise RuntimeError("Claude permission bridge is not initialized")
        return ClaudeToolHooks(self._bridge, self).matchers()

    @staticmethod
    @override
    def event_arguments(source_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Normalize Claude native file arguments for harness events."""
        result = dict(arguments)
        if source_name in {"Read", "Write", "Edit", "NotebookEdit"}:
            path = result.pop("file_path", None) or result.pop("notebook_path", None)
            if path is not None:
                result["path"] = path
        return result

    async def _can_use_tool(
        self,
        source_name: str,
        arguments: dict[str, Any],
        context: ToolPermissionContext,
    ) -> PermissionResult:
        """Resolve a native permission request through the run's bridge."""
        if self._bridge is None:
            return PermissionResultDeny(message="No active OpenCuria permission bridge")
        return self._bridge.can_use_tool(self, source_name, arguments, context)
