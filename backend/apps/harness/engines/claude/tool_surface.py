"""OpenCuria tools exposed to the Claude CLI through in-process MCP servers."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from typing import Any

import structlog

from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition, get_agent
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts.engine import RunOptions
from apps.harness.media.context import mcp_content_blocks
from apps.harness.prompts.opencuria import opencuria_context
from apps.harness.providers.base import ToolSchema
from apps.harness.redaction import redact_text
from apps.harness.tools.base import ToolContext, ToolError, ToolRegistry, ToolResult
from common import stream_diagnostics

from .hooks import ClaudeToolHooks
from .mcp_bridge import mcp_attachment_content
from .policy import (
    native_tools_for_claude,
    tool_schemas_for_claude,
)
from .runtime_state import MAX_MANAGED_PROMPT_BYTES
from .sdk_server import DynamicSdkServer
from .servers import PLUGIN_SERVER_NAME, SERVER_NAME

log = structlog.get_logger(__name__)


class ClaudeToolSurface:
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
                name in {"question", "todowrite"}
                or name.startswith(("process_", "mcp_"))
                or permission_key.startswith("mcp_")
            ):
                eligible.register(tool)
        return tool_schemas_for_claude(
            tools=eligible,
            agent=agent,
            evaluator=self.evaluator,
            mode=mode,
            depth=depth,
            max_depth=max_depth,
        )

    def _bridge_schemas_for_sdk(
        self, schemas: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Use source names when safe; otherwise preserve registry aliases."""
        registry_names = {tool.name.strip().lower() for tool in self.tools.list()}
        raw_by_name = {
            tool.name.strip().lower(): tool
            for tool in self.tools.list()
            if getattr(tool, "original_name", "")
        }
        original_counts: dict[str, int] = {}
        for tool in raw_by_name.values():
            original = str(tool.original_name).strip().lower()
            original_counts[original] = original_counts.get(original, 0) + 1

        result: list[dict[str, Any]] = []
        for schema in schemas:
            name = str(schema.get("name") or "")
            registered = raw_by_name.get(name.lower())
            original = str(getattr(registered, "original_name", "") or "")
            if (
                original
                and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", original)
                and original_counts.get(original.lower()) == 1
                and original.lower() not in registry_names
            ):
                schema = {**schema, "name": original}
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
    ) -> list[Any]:
        from claude_agent_sdk import tool as sdk_tool

        definitions = []
        wire_schemas = self._bridge_schemas_for_sdk(schemas)
        self._wire_to_registry = {}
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
                    if getattr(item, "original_name", "") == wire_name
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
            self._wire_to_registry[wire_name] = registry_name
            definitions.append(
                sdk_tool(
                    wire_name,
                    str(wire_schema.get("description") or wire_name),
                    wire_schema.get("input_schema") or {"type": "object"},
                )(self._counted(self._mcp_handler(wire_name, registry_name), server))
            )
        return definitions

    def _counted(
        self,
        handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
        server: str,
    ) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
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
            log.warning("claude_plugin_refresh_failed", exc_info=True)
            return ""
        if change and change.tools_changed:
            self._plugin_tools_pending = True
        if self._plugin_tools_pending:
            await self._publish_plugin_tools(calling_server)
        return change.message(self._claude_tool_name) if change else ""

    def _claude_tool_name(self, registry_name: str) -> str:
        """The name Claude Code knows a registry tool by."""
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
        from claude_agent_sdk._internal.sdk_mcp_bridge import SdkMcpBridge

        if self._sdk_calls_in_flight.get(PLUGIN_SERVER_NAME, 0) or (
            calling_server == PLUGIN_SERVER_NAME
        ):
            return
        self._plugin_tools_pending = False
        agent, options = self._agent, self._options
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
            self._wire_to_registry[definition.name]: definition.name
            for definition in definitions
        }
        query = self._client._query
        registered = self._plugin_server is not None
        if self._plugin_server is None:
            if not definitions:
                return
            self._plugin_server = DynamicSdkServer(PLUGIN_SERVER_NAME)
            instance = self._plugin_server.config["instance"]
            query.sdk_mcp_servers[PLUGIN_SERVER_NAME] = instance
            query._sdk_mcp_bridges[PLUGIN_SERVER_NAME] = SdkMcpBridge(
                PLUGIN_SERVER_NAME, instance
            )
        if not self._plugin_server.set_tools(definitions) and registered:
            return
        servers = {SERVER_NAME: {"type": "sdk", "name": SERVER_NAME}}
        try:
            if registered:
                await query._send_control_request(
                    {"subtype": "mcp_set_servers", "servers": servers}
                )
            if definitions:
                servers[PLUGIN_SERVER_NAME] = {
                    "type": "sdk",
                    "name": PLUGIN_SERVER_NAME,
                }
                await query._send_control_request(
                    {"subtype": "mcp_set_servers", "servers": servers}
                )
                await self._await_plugin_server()
            log.info("claude_plugin_tools_published", tools=len(definitions))
        except Exception as exc:
            log.warning("claude_plugin_tools_publish_failed", error=type(exc).__name__)

    async def _await_plugin_server(self, timeout: float = 15.0) -> None:
        """Wait until the CLI finished connecting the plugin server."""
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            status = await self._client.get_mcp_status()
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

    async def _native_pre_tool(
        self,
        call_id: str,
        source_tool: str,
        *,
        arguments: dict[str, Any] | None = None,
    ) -> None:
        """Record a bounded before-image once before an allowed native edit."""
        if call_id in self._native_file_snapshots:
            return
        raw_arguments = arguments or self._tool_arguments.get(call_id, {})
        snapshot = await self._native_file_change_tracker.capture_before(
            source_tool, raw_arguments
        )
        if snapshot is not None:
            self._native_file_snapshots[call_id] = snapshot

    def _clear_native_snapshot(self, call_id: str) -> None:
        """Discard a pre-edit snapshot after failure or an abandoned call."""
        self._native_file_snapshots.pop(call_id, None)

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
        await self._publish(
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

    def _mcp_handler(
        self, wire_name: str, name: str
    ) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
        from mcp.server.lowlevel.server import request_ctx

        async def handle(arguments: dict[str, Any]) -> dict[str, Any]:
            options = self._options
            agent = self._agent
            bridge = self._bridge
            if options is None or agent is None or bridge is None:
                return self._mcp_error("Claude tool call is outside an active run")
            # Tool calls from separate turns may have identical arguments;
            # SDK metadata is the primary correlation mechanism. The FIFO
            # fallback is safe only when the SDK omits that correlation key.
            try:
                metadata = request_ctx.get().meta
            except LookupError:
                metadata = None
            extra = metadata.model_extra or {} if metadata is not None else {}
            nested = extra.get("claudecode") or extra.get("claudeCode") or {}
            nested = nested if isinstance(nested, dict) else {}
            preferred_id = str(
                extra.get("tool_use_id")
                or extra.get("claudecode/toolUseId")
                or nested.get("toolUseId")
                or nested.get("tool_use_id")
                or ""
            )
            # A supplied identity is authoritative. An invalid, duplicated, or
            # mismatched identity must never consume another call via FIFO.
            call_id = await bridge.take_mcp_call(
                name, arguments, preferred_call_id=preferred_id
            )
            if not call_id:
                return self._mcp_error("Tool call was not approved by OpenCuria")
            state = self._tool_events.get(call_id)
            if state is None:
                return self._mcp_error("Authorized tool call is no longer active")
            if state.get("permission_decision") != "allow":
                bridge.discard_mcp_call(call_id)
                await self._finish_tool_error(
                    call_id,
                    "MCP tool permission requires OpenCuria approval",
                    parent_id=state.get("parent_tool_use_id"),
                )
                return self._mcp_error(
                    "MCP tool permission requires OpenCuria approval"
                )
            try:
                tool_agent = get_agent(str(state.get("agent_name") or agent.name))
            except KeyError:
                tool_agent = agent
            context = ToolContext(
                session_id=options.session_id or "session",
                workspace_id=options.workspace_id or self.accessor.workspace_id,
                accessor=self.accessor,
                agent_name=tool_agent.name,
                directory=self._cwd,
                depth=int(state.get("depth", options.depth)),
                max_depth=options.max_depth or DEFAULT_MAX_DEPTH,
                model=self._model,
                registry=self.tools,
                run_subagent=options.run_subagent,
                call_id=call_id,
                on_question=options.on_question,
                question_timeout=options.question_timeout,
                agent_scope=(
                    f"claude:{state['parent_tool_use_id']}"
                    if state.get("parent_tool_use_id")
                    else ""
                ),
            )
            try:
                result = await self.tools.execute(name, arguments, context)
            except asyncio.CancelledError:
                self._tool_results.pop(call_id, None)
                self._bridge.discard_mcp_call(call_id)
                await self._finish_tool_error(
                    call_id,
                    "Tool execution was interrupted",
                    parent_id=state.get("parent_tool_use_id"),
                )
                raise
            except Exception as exc:
                message = "OpenCuria tool execution failed"
                if isinstance(exc, ToolError) and exc.content is not None:
                    message = str(exc)
                result = ToolResult(output=message, metadata={"is_error": True})
                self._tool_results[call_id] = result
                return {
                    "content": (
                        mcp_content_blocks(exc.content)
                        if isinstance(exc, ToolError) and exc.content is not None
                        else [{"type": "text", "text": message}]
                    ),
                    "is_error": True,
                }
            self._tool_results[call_id] = result
            state["tool_result_metadata"] = dict(result.metadata)
            if result.metadata.get("is_error"):
                self._tool_results[call_id] = result
                return {
                    "content": [{"type": "text", "text": result.output[:4000]}],
                    "is_error": True,
                }
            content = []
            if result.content is not None and not result.truncated:
                return {
                    "content": mcp_content_blocks(result.content),
                    "is_error": False,
                }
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

        return handle

    def _safe_error_text(self, error: Any, *, limit: int = 4000) -> str:
        """Return bounded, redacted error text safe for UI/model events."""
        text = redact_text(str(error or "Claude run failed"))
        for secret in self.auth_env.values():
            if isinstance(secret, str) and len(secret) >= 4:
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

    async def _agent_definitions(self) -> dict[str, Any]:
        """Give SDK children their own scoped tools and the project/run context."""
        from claude_agent_sdk import AgentDefinition as SdkAgentDefinition

        from apps.harness.agents.definitions import list_agents

        definitions = {}
        options = self._options or RunOptions()
        for child in list_agents(mode="subagent"):
            if child.name == "computeruse":
                continue
            depth = options.depth + 1
            native = native_tools_for_claude(
                tools=self.tools,
                agent=child,
                evaluator=self.evaluator,
                mode=self._mode,
                depth=depth,
                max_depth=options.max_depth,
                selected_skills=sorted(self._managed_skill_names),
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

    def _permission_hooks(self) -> dict[str, list[Any]]:
        """Build the permission and subagent lifecycle hooks of this run."""
        if self._bridge is None:
            raise RuntimeError("Claude permission bridge is not initialized")
        return ClaudeToolHooks(self._bridge, self).matchers()

    @staticmethod
    def _event_arguments(source_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Normalize Claude native file arguments for harness events."""
        result = dict(arguments)
        if source_name in {"Read", "Write", "Edit", "NotebookEdit"}:
            path = result.pop("file_path", None) or result.pop("notebook_path", None)
            if path is not None:
                result["path"] = path
        return result

    async def _can_use_tool(
        self, source_name: str, arguments: dict[str, Any], context: Any
    ) -> Any:
        if self._bridge is None:
            from claude_agent_sdk import PermissionResultDeny

            return PermissionResultDeny(message="No active OpenCuria permission bridge")
        return await self._bridge.can_use_tool(self, source_name, arguments, context)
