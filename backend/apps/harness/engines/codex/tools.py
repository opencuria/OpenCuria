"""Authorize Codex dynamic tools through the common managed-tool dispatcher."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any

import structlog

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.agents.definitions import AgentDefinition
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.shared.shellpolicy import shell_command_is_explore_safe
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import is_permission_scope, permission_scope
from apps.harness.redaction import redact_action, redact_title
from apps.harness.tools.base import Tool, ToolContext, ToolRegistry
from apps.harness.tools.invocation import AuthorizedToolDispatcher, _PendingToolCall

log = structlog.get_logger(__name__)


def is_extension_tool(tool: Tool) -> bool:
    """Expose the same small integration surface as Claude, never native duplicates."""
    name = tool.name.strip().lower()
    key = (tool.permission_key or name).strip().lower()
    return (
        name in {"question", "todowrite"}
        or name.startswith(("process_", "mcp_"))
        or key.startswith("mcp_")
    )


class ManagedToolInvoker(AuthorizedToolDispatcher):
    """Adapt Codex RPC calls without requiring a native model or provider."""

    def __init__(
        self,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor | None,
        emit: Callable[[dict[str, Any]], Awaitable[None]],
        evaluator: PermissionEvaluator | None = None,
        *,
        secrets: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        """Configure dispatch and a live secret source (including refreshed auth)."""
        super().__init__(tools=tools, accessor=accessor, emit=emit, evaluator=evaluator)
        self._secrets = secrets or (lambda: ())
        self.seen: set[str] = set()
        self.active: dict[str, str] = {}

    def _permission_log_action(self, action: str) -> str:
        """Keep provider secrets out of dispatch diagnostic logs."""
        return redact_action(super()._permission_log_action(action), self._secrets())

    async def _resolve_ask(
        self,
        *,
        tool_name: str,
        action: str,
        title: str,
        call_id: str,
        step: int,
        doom_loop: bool,
        opts: RunOptions,
    ) -> bool:
        """Persist only safe exact-action scopes, never raw provider credentials."""
        secrets = tuple(self._secrets())
        display = redact_action(action, secrets)
        scope = permission_scope(action, display)
        callback = opts.on_permission

        async def safe_permission(**kwargs: Any) -> str:
            kwargs["action"] = display
            if is_permission_scope(scope):
                kwargs["permission_action"] = scope
            assert callback is not None
            return await callback(**kwargs)

        return await super()._resolve_ask(
            tool_name=tool_name,
            action=scope,
            title=redact_title(title, secrets),
            call_id=call_id,
            step=step,
            doom_loop=doom_loop,
            opts=replace(opts, on_permission=safe_permission if callback else None),
        )

    def _decide(
        self,
        agent: AgentDefinition,
        tool_name: str,
        action: str,
        mode: str,
        **kwargs: Any,
    ) -> str:
        """Keep primary plan edits gated even if a caller passed the build role."""
        decision = super()._decide(agent, tool_name, action, mode, **kwargs)
        if (
            (agent.name == "plan" or (agent.name == "build" and mode == "plan"))
            and self._permission_key(tool_name) == "edit"
            and decision == "allow"
        ):
            return "ask"
        return decision

    async def _send(self, event: dict[str, Any]) -> None:
        """Track lifecycle balance before forwarding engine events."""
        key = event.get("call_id")
        if event.get("type") == "tool_queued":
            self.active[key] = event.get("tool", "tool")
        elif event.get("type") in {"tool_completed", "tool_error"}:
            self.active.pop(key, None)
        await self._emit(event)

    async def finish_abandoned(self) -> None:
        """Close outstanding call lifecycles when the app-server ends."""
        for key, tool in list(self.active.items()):
            await self._send(
                {
                    "type": "tool_error",
                    "step": 1,
                    "call_id": key,
                    "tool": tool,
                    "error": "Codex run ended before tool completion",
                }
            )

    def schemas(
        self, agent: AgentDefinition, mode: str, opts: RunOptions
    ) -> list[dict[str, Any]]:
        """Register a stable ceiling; every invocation uses current permissions.

        A thread retains its dynamic signatures across plan/build transitions.
        Registry/schema changes still alter the fingerprint and require a fork.
        Role, depth and policy filtering belong to dispatch, not registration.
        """
        return [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "inputSchema": tool.parameters_schema(),
            }
            for tool in self.tools.list()
            if is_extension_tool(tool)
        ]

    async def invoke(
        self,
        params: dict[str, Any],
        *,
        agent: AgentDefinition,
        mode: str,
        opts: RunOptions,
        model: str,
        allowed: set[str],
    ) -> dict[str, Any]:
        """Validate an RPC request and dispatch under this run's live policy."""
        name = str(params.get("tool") or "")
        call_id = str(params.get("callId") or "")
        args = params.get("arguments")
        if call_id in self.seen:
            return {
                "contentItems": [
                    {
                        "type": "inputText",
                        "text": (
                            "Duplicate tool request rejected; "
                            "original action not repeated."
                        ),
                    }
                ],
                "success": False,
            }
        self.seen.add(call_id)
        if len(self.seen) > 4096:
            raise RuntimeError("Codex tool count limit reached")
        error = ""
        if (
            not call_id
            or name not in allowed
            or name not in {x["name"] for x in self.schemas(agent, mode, opts)}
            or not isinstance(args, dict)
            or params.get("namespace")
            or (name == "task" and opts.run_subagent is None)
        ):
            error = "Tool is not authorized in the current run"
        elif agent.name == "explore" and (
            name in {"write", "edit", "task"}
            or name.startswith(("mcp_", "process_"))
            or (
                name == "bash"
                and not shell_command_is_explore_safe(str(args.get("command") or ""))
            )
        ):
            error = "Explore permits only read-only tools and allowlisted shell reads"
        if error:
            await self._send(
                {
                    "type": "tool_error",
                    "step": 1,
                    "call_id": call_id,
                    "tool": name,
                    "error": error,
                }
            )
            return {
                "contentItems": [{"type": "inputText", "text": error}],
                "success": False,
            }
        raw = json.dumps(args, ensure_ascii=False)
        if len(raw.encode()) > 256 * 1024:
            raise ValueError("Codex tool arguments exceed limit")
        await self._send(
            {
                "type": "tool_queued",
                "step": 1,
                "call_id": call_id,
                "tool": name,
                "arguments": raw,
            }
        )
        ctx = ToolContext(
            session_id=opts.session_id,
            workspace_id=opts.workspace_id,
            accessor=self.accessor,
            agent_name=agent.name,
            directory=opts.cwd,
            depth=opts.depth,
            max_depth=opts.max_depth,
            model=model,
            registry=self.tools,
            run_subagent=opts.run_subagent,
            on_question=opts.on_question,
            question_timeout=opts.question_timeout,
            agent_scope=str(params.get("agentScope") or ""),
        )
        outcome = await self._dispatch_tool_call(
            call=_PendingToolCall(call_id, name, args, raw),
            ctx=ctx,
            agent=agent,
            mode=mode,
            step=1,
            depth=opts.depth,
            max_depth=opts.max_depth,
            doom_loop=False,
            opts=opts,
        )
        from .media import dynamic_content

        try:
            content = await dynamic_content(outcome.message.content)
        except ValueError as exc:
            # Conversion failures must be visible after observable tool effects.
            return {
                "success": False,
                "contentItems": [{"type": "inputText", "text": str(exc)}],
            }
        return {"contentItems": content, "success": outcome.result is not None}


@dataclass
class CodexToolPlan:
    """How one run exposes its authorized tools to Codex.

    Dynamic tools are fixed per thread; tools omitted from ``code_mode`` are
    served by native relay MCP servers that follow the current registry.
    """

    fingerprint: str
    thread_dynamic: list[str]
    allowed: set[str]
    dynamic_schemas: list[dict[str, Any]] = field(default_factory=list)
    native_groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    native_names: dict[str, dict[str, str]] = field(default_factory=dict)
    native_managed_tools: set[str] = field(default_factory=set)


def plan_tools(
    tools: ToolRegistry,
    schemas: list[dict[str, Any]],
    *,
    engine_state: dict[str, Any],
    resumed: bool,
    session_id: str,
) -> CodexToolPlan:
    """Split *schemas* into thread-bound dynamic tools and native MCP servers."""
    signatures = [
        {
            **spec,
            "omit_tools_from": list(tools.get(spec["name"]).omit_tools_from),
        }
        if tools.get(spec["name"]).omit_tools_from
        else spec
        for spec in schemas
    ]
    fingerprint = hashlib.sha256(
        json.dumps(signatures, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    current_dynamic = sorted(
        spec["name"]
        for spec in schemas
        if "code_mode" not in tools.get(spec["name"]).omit_tools_from
    )
    # A thread keeps the dynamic tools it started with. When plugins were
    # enabled, disabled or edited since, resume with that original set:
    # tools that disappeared answer with an error, tools added later
    # arrive with the next new chat. Native relay servers follow the
    # current registry on every run.
    thread_dynamic = current_dynamic
    if resumed:
        stored = engine_state.get("codex_dynamic_tools")
        if isinstance(stored, list):
            thread_dynamic = [str(name) for name in stored]
        if engine_state.get("codex_tools") != fingerprint:
            log.info(
                "codex_tool_set_changed",
                session_id=session_id,
                added=sorted(set(current_dynamic) - set(thread_dynamic)),
                removed=sorted(set(thread_dynamic) - set(current_dynamic)),
            )
            fingerprint = str(engine_state.get("codex_tools") or fingerprint)
    plan = CodexToolPlan(
        fingerprint=fingerprint,
        thread_dynamic=thread_dynamic,
        allowed={
            spec["name"]
            for spec in schemas
            if spec["name"] in thread_dynamic
            or "code_mode" in tools.get(spec["name"]).omit_tools_from
        },
    )
    for spec in schemas:
        tool = tools.get(spec["name"])
        if "code_mode" not in tool.omit_tools_from:
            plan.dynamic_schemas.append(spec)
            continue
        server = tool.native_mcp_server
        name = tool.original_name
        plan.native_groups.setdefault(server, []).append(
            {
                "name": name,
                "description": spec["description"],
                "inputSchema": spec["inputSchema"],
                **({"annotations": tool.annotations} if tool.annotations else {}),
            }
        )
        plan.native_names.setdefault(server, {})[name] = spec["name"]
        plan.native_managed_tools.add(f"mcp__{server}__{name}")
    return plan
