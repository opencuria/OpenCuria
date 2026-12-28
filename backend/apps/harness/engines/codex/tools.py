"""Authorize Codex dynamic tools through the common managed-tool dispatcher."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, NoReturn, Protocol, runtime_checkable

import structlog
from typing_extensions import override

from apps.harness.access.base import WorkspaceAccessor
from apps.harness.agents.definitions import AgentDefinition
from apps.harness.contracts.engine import PermissionCallback, RunOptions
from apps.harness.contracts.handover import SKIPPED_CALL_OUTPUT, RunPausing
from apps.harness.engines.shared.shellpolicy import shell_command_is_explore_safe
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.scopes import is_permission_scope, permission_scope
from apps.harness.permissions.vocabulary import (
    EXPLORE_DENIED_REGISTRY_PREFIXES,
    EXPLORE_DENIED_REGISTRY_TOOLS,
    EXTENSION_TOOLS,
)
from apps.harness.redaction import redact_action, redact_title
from apps.harness.tools.base import Tool, ToolContext, ToolRegistry
from apps.harness.tools.invocation import (
    AuthorizedToolDispatcher,
    DispatchScope,
    PendingToolCall,
    PermissionAsk,
    ReservedRule,
)

from .carry import PutOffCall
from .media import dynamic_content

log = structlog.get_logger(__name__)

#: OpenCuria's todo tool. Threads started before Codex's own ``update_plan`` was
#: offered have it as a dynamic tool and keep it; new threads never get it.
TODO_TOOL = "todowrite"


@runtime_checkable
class NativeRelayTool(Protocol):
    """A tool Codex can reach through a native MCP relay server.

    MCP server tools and the desktop claim tool carry their native server and
    original tool name; ``code_mode`` in ``omit_tools_from`` selects the relay.
    """

    native_mcp_server: str
    original_name: str
    annotations: dict[str, Any] | None


def is_extension_tool(tool: Tool) -> bool:
    """Expose the same small integration surface as Claude, never native duplicates."""
    name = tool.name.strip().lower()
    key = (tool.permission_key or name).strip().lower()
    return (
        name in EXTENSION_TOOLS
        or name == TODO_TOOL
        or name.startswith(("process_", "mcp_"))
        or key.startswith("mcp_")
    )


@dataclass(frozen=True)
class ToolCallScope:
    """The live run policy one managed tool call is dispatched under."""

    agent: AgentDefinition
    mode: str
    opts: RunOptions
    model: str
    #: Tool names this thread may call (its dynamic tools and native relays).
    allowed: set[str]


def _tool_result(text: str) -> dict[str, Any]:
    """Return a failed dynamic tool result carrying *text*."""
    return {"contentItems": [{"type": "inputText", "text": text}], "success": False}


def _redacting_permission(
    callback: PermissionCallback, display: str, scope: str
) -> PermissionCallback:
    """Wrap *callback* so it only ever sees the redacted action and safe scope."""

    async def safe_permission(**kwargs: str) -> str:
        kwargs["action"] = display
        if is_permission_scope(scope):
            kwargs["permission_action"] = scope
        return await callback(**kwargs)

    return safe_permission


class ManagedToolInvoker(AuthorizedToolDispatcher):
    """Adapt Codex RPC calls without requiring a native model or provider."""

    def __init__(
        self,
        tools: ToolRegistry,
        accessor: WorkspaceAccessor,
        emit: Callable[[dict[str, Any]], Awaitable[None]],
        evaluator: PermissionEvaluator | None = None,
        *,
        secrets: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        """Configure dispatch and a live secret source (including refreshed auth)."""
        super().__init__(tools=tools, accessor=accessor, emit=emit, evaluator=evaluator)
        self._secrets: Callable[[], Iterable[str]] = secrets or (lambda: ())
        self.seen: set[str] = set()
        self.active: dict[str, str] = {}
        #: Calls the turn did not carry out in the worker it came from, or here,
        #: before it left. The model asks for them again.
        self.put_off: list[PutOffCall] = []
        self._open_calls = 0
        self._handed_in = asyncio.Event()

    def begin_turn(self, put_off: Iterable[PutOffCall] = ()) -> None:
        """Forget the last turn; expect the calls *put_off* in another worker."""
        self.seen.clear()
        self.put_off = list(put_off)
        self.active = {call.id: call.tool for call in self.put_off}

    @override
    def _permission_log_action(self, action: str) -> str:
        """Keep provider secrets out of dispatch diagnostic logs."""
        return redact_action(super()._permission_log_action(action), self._secrets())

    @override
    async def _resolve_ask(self, ask: PermissionAsk, opts: RunOptions) -> bool:
        """Persist only safe exact-action scopes, never raw provider credentials."""
        secrets = tuple(self._secrets())
        display = redact_action(ask.action, secrets)
        scope = permission_scope(ask.scope or ask.action, display)
        callback = opts.on_permission
        return await super()._resolve_ask(
            replace(
                ask, action=scope, scope="", title=redact_title(ask.title, secrets)
            ),
            replace(
                opts,
                on_permission=(
                    _redacting_permission(callback, display, scope)
                    if callback
                    else None
                ),
            ),
        )

    @override
    def _decide(
        self,
        agent: AgentDefinition,
        tool_name: str,
        action: str,
        mode: str,
        *,
        reserved: ReservedRule | None = None,
    ) -> str:
        """Keep primary plan edits gated even if a caller passed the build role."""
        decision = super()._decide(agent, tool_name, action, mode, reserved=reserved)
        if (
            (agent.name == "plan" or (agent.name == "build" and mode == "plan"))
            and self._permission_key(tool_name) == "edit"
            and decision == "allow"
        ):
            return "ask"
        return decision

    async def authorize_read(
        self, agent: AgentDefinition, path: str, mode: str, opts: RunOptions
    ) -> bool:
        """Apply the current read policy (asking if required) to user media."""
        decision = self._decide(agent, "read", path, mode)
        if decision == "allow":
            return True
        if decision == "deny":
            return False
        ask = PermissionAsk("read", path, f"Read {path}", f"media-{uuid.uuid4()}")
        return await self._resolve_ask(ask, opts)

    @override
    async def _send(self, event: dict[str, Any]) -> None:
        """Track lifecycle balance before forwarding engine events."""
        key = event.get("call_id")
        if isinstance(key, str):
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

    async def finish_skipped(self) -> None:
        """Close the calls the model did not ask for again; they are no failure."""
        skipped, self.put_off = self.put_off, []
        for call in skipped:
            await self._send(
                {
                    "type": "tool_completed",
                    "step": 1,
                    "call_id": call.id,
                    "tool": call.tool,
                    "output": SKIPPED_CALL_OUTPUT,
                    "attachments": [],
                }
            )

    async def hand_in(self) -> None:
        """Wait until every open call of a turn that leaves is put off."""
        while self._open_calls:
            self._handed_in.clear()
            await self._handed_in.wait()

    def _take_put_off(self, name: str, arguments: object) -> PutOffCall | None:
        """Return the call that the model asks for again, once."""
        wanted = _identity(name, arguments)
        for call in self.put_off:
            if _identity(call.tool, call.arguments) == wanted:
                self.put_off.remove(call)
                return call
        return None

    def schemas(self) -> list[dict[str, Any]]:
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

    def _authorized(
        self, name: str, params: dict[str, Any], scope: ToolCallScope
    ) -> bool:
        """Return whether this thread may call *name* in the current run."""
        return (
            bool(params.get("callId"))
            and name in scope.allowed
            and name in {x["name"] for x in self.schemas()}
            and not params.get("namespace")
            and not (name == "task" and scope.opts.run_subagent is None)
        )

    def _rejection(
        self, params: dict[str, Any], args: object, scope: ToolCallScope
    ) -> str:
        """Return why the run may not make this call ("" when it may)."""
        name = str(params.get("tool") or "")
        if not isinstance(args, dict) or not self._authorized(name, params, scope):
            return "Tool is not authorized in the current run"
        if scope.agent.name == "explore" and not _explore_permits(name, args):
            return "Explore permits only read-only tools and allowlisted shell reads"
        return ""

    def _context(self, params: dict[str, Any], scope: ToolCallScope) -> ToolContext:
        """Return the tool context of one dispatched call."""
        accessor = self.accessor
        if accessor is None:
            raise RuntimeError("Codex managed tools require a workspace")
        opts = scope.opts
        return ToolContext(
            session_id=opts.session_id,
            workspace_id=opts.workspace_id,
            accessor=accessor,
            agent_name=scope.agent.name,
            directory=opts.cwd,
            depth=opts.depth,
            max_depth=opts.max_depth,
            model=scope.model,
            registry=self.tools,
            run_subagent=opts.run_subagent,
            on_question=opts.on_question,
            question_timeout=opts.question_timeout,
            agent_scope=str(params.get("agentScope") or ""),
        )

    async def invoke(
        self, params: dict[str, Any], scope: ToolCallScope
    ) -> dict[str, Any]:
        """Validate an RPC request and dispatch under this run's live policy.

        Once the turn is to go on in another worker there is no answer: the
        model asks again there.
        """
        gate = scope.opts.pause
        if not gate.leaving:
            gate.begin()
            self._open_calls += 1
            try:
                return await self._invoke(params, scope)
            except RunPausing:
                log.info("codex_call_put_off", tool=str(params.get("tool") or ""))
            finally:
                self._open_calls -= 1
                self._handed_in.set()
                gate.end()
        return await _never()

    async def _invoke(
        self, params: dict[str, Any], scope: ToolCallScope
    ) -> dict[str, Any]:
        name = str(params.get("tool") or "")
        call_id = str(params.get("callId") or "")
        if call_id in self.seen:
            return _tool_result(
                "Duplicate tool request rejected; original action not repeated."
            )
        self.seen.add(call_id)
        if len(self.seen) > 4096:
            raise RuntimeError("Codex tool count limit reached")
        args = params.get("arguments")
        # Calls of a subagent are never put off: it keeps its turn here.
        known = None if params.get("agentScope") else self._take_put_off(name, args)
        error = self._rejection(params, args, scope)
        if error or not isinstance(args, dict):
            await self._send(
                {
                    "type": "tool_error",
                    "step": 1,
                    "call_id": known.id if known else call_id,
                    "tool": name,
                    "error": error,
                }
            )
            return _tool_result(error)
        arguments: dict[str, Any] = args
        raw = json.dumps(arguments, ensure_ascii=False)
        if len(raw.encode()) > 256 * 1024:
            raise ValueError("Codex tool arguments exceed limit")
        call = PendingToolCall(call_id, name, arguments, raw)
        if known is None:
            await self._send(
                {
                    "type": "tool_queued",
                    "step": 1,
                    "call_id": call_id,
                    "tool": name,
                    "arguments": raw,
                }
            )
        else:
            call.call_id, call.title = known.id, known.title
            call.asked, call.approved = known.asked, known.approved
            call.started = known.started
        return await self._dispatch(call, params, scope)

    async def _dispatch(
        self, call: PendingToolCall, params: dict[str, Any], scope: ToolCallScope
    ) -> dict[str, Any]:
        """Carry out one call the chat shows, or remember how far it got."""
        try:
            outcome = await self._dispatch_tool_call(
                call,
                DispatchScope(
                    ctx=self._context(params, scope),
                    agent=scope.agent,
                    mode=scope.mode,
                    opts=scope.opts,
                    depth=scope.opts.depth,
                    max_depth=scope.opts.max_depth,
                ),
                step=1,
            )
        except RunPausing:
            self.put_off.append(
                PutOffCall(
                    call.call_id,
                    call.name,
                    call.arguments,
                    call.title,
                    asked=call.asked,
                    approved=call.approved,
                    started=call.started,
                )
            )
            raise
        try:
            content = await dynamic_content(outcome.message.content)
        except ValueError as exc:
            # Conversion failures must be visible after observable tool effects.
            return {
                "success": False,
                "contentItems": [{"type": "inputText", "text": str(exc)}],
            }
        return {"contentItems": content, "success": outcome.result is not None}


async def _never() -> NoReturn:
    """Wait until the app-server is closed, which cancels every open request."""
    while True:
        await asyncio.Event().wait()


def _identity(name: str, arguments: object) -> str:
    """Return what makes two calls the same, exact to the type of every value."""
    return json.dumps([name, arguments], sort_keys=True)


def _explore_permits(name: str, args: Mapping[str, object]) -> bool:
    """Return whether the read-only explore agent may make this call."""
    if name in EXPLORE_DENIED_REGISTRY_TOOLS or name.startswith(
        EXPLORE_DENIED_REGISTRY_PREFIXES
    ):
        return False
    return name != "bash" or shell_command_is_explore_safe(
        str(args.get("command") or "")
    )


@dataclass
class CodexToolPlan:
    """How one run exposes its authorized tools to Codex.

    Dynamic tools are fixed per thread; tools omitted from ``code_mode`` are
    served by native relay MCP servers that follow the current registry.
    """

    fingerprint: str
    thread_dynamic: list[str]
    allowed: set[str]
    #: Whether Codex offers its own ``update_plan`` (else ``todowrite``).
    native_plan: bool = True
    dynamic_schemas: list[dict[str, Any]] = field(default_factory=list)
    native_groups: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    native_names: dict[str, dict[str, str]] = field(default_factory=dict)
    native_managed_tools: set[str] = field(default_factory=set)


def _native_relay_tool(tool: Tool) -> NativeRelayTool | None:
    """Return *tool* when Codex reaches it through a native relay MCP server."""
    if isinstance(tool, NativeRelayTool) and "code_mode" in tool.omit_tools_from:
        return tool
    return None


def _thread_dynamic(
    current_dynamic: list[str],
    fingerprint: str,
    engine_state: Mapping[str, object],
    session_id: str,
) -> tuple[list[str], str]:
    """Return the dynamic tools and fingerprint a resumed thread started with.

    When plugins were enabled, disabled or edited since, the thread resumes
    with that original set: tools that disappeared answer with an error,
    tools added later arrive with the next new chat. Native relay servers
    follow the current registry on every run.
    """
    stored = engine_state.get("codex_dynamic_tools")
    thread_dynamic = (
        [str(name) for name in stored] if isinstance(stored, list) else current_dynamic
    )
    if engine_state.get("codex_tools") != fingerprint:
        log.info(
            "codex_tool_set_changed",
            session_id=session_id,
            added=sorted(set(current_dynamic) - set(thread_dynamic)),
            removed=sorted(set(thread_dynamic) - set(current_dynamic)),
        )
        fingerprint = str(engine_state.get("codex_tools") or fingerprint)
    return thread_dynamic, fingerprint


def _keeps_todo_tool(engine_state: Mapping[str, object], *, resumed: bool) -> bool:
    """Return whether the thread was started with OpenCuria's todo tool."""
    if not resumed:
        return False
    stored = engine_state.get("codex_dynamic_tools")
    # Threads without a recorded tool set are older than ``update_plan`` here.
    return not isinstance(stored, list) or TODO_TOOL in stored


def _add_native_tool(
    plan: CodexToolPlan, tool: NativeRelayTool, spec: dict[str, Any]
) -> None:
    """Serve *tool* through its native relay server in *plan*."""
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


def plan_tools(
    tools: ToolRegistry,
    schemas: list[dict[str, Any]],
    *,
    engine_state: Mapping[str, object],
    resumed: bool,
    session_id: str,
) -> CodexToolPlan:
    """Split *schemas* into thread-bound dynamic tools and native MCP servers."""
    native_plan = not _keeps_todo_tool(engine_state, resumed=resumed)
    if native_plan:
        schemas = [spec for spec in schemas if spec["name"] != TODO_TOOL]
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
    native = {
        spec["name"]: _native_relay_tool(tools.get(spec["name"])) for spec in schemas
    }
    current_dynamic = sorted(name for name, tool in native.items() if tool is None)
    thread_dynamic = current_dynamic
    if resumed:
        thread_dynamic, fingerprint = _thread_dynamic(
            current_dynamic, fingerprint, engine_state, session_id
        )
    plan = CodexToolPlan(
        fingerprint=fingerprint,
        thread_dynamic=thread_dynamic,
        allowed={
            name
            for name, tool in native.items()
            if name in thread_dynamic or tool is not None
        },
        native_plan=native_plan,
    )
    for spec in schemas:
        tool = native[spec["name"]]
        if tool is None:
            plan.dynamic_schemas.append(spec)
        else:
            _add_native_tool(plan, tool, spec)
    return plan
