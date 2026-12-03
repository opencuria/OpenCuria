"""Fail-closed OpenCuria policy adapters for Claude Code tool hooks."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from claude_agent_sdk import (
    PermissionResult,
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
)
from claude_agent_sdk.types import PreToolUseHookSpecificOutput, SyncHookJSONOutput

from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import (
    AgentDefinition,
    canonical_subagent_type,
    get_agent,
)
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.shared.shellpolicy import shell_command_is_explore_safe
from apps.harness.permissions.evaluator import ASK, DENY, PermissionEvaluator
from apps.harness.permissions.scopes import is_permission_scope, permission_scope
from apps.harness.redaction import redact_action, redact_title
from apps.harness.tools.base import ToolRegistry
from apps.harness.tools.invocation import approval_action, approval_title

from .policy import (
    NATIVE_TOOL_KEYS,
    ToolScope,
    decide_tool,
    registry_tool_identity,
    tool_identity,
)
from .ports import ClaudeEnginePort, SubagentIdentities
from .servers import claude_code_call_id, managed_wire_name, mcp_request_metadata

#: How long a managed MCP call waits for the user's approval of its hook.
MCP_APPROVAL_WAIT_SECONDS = 15.0
#: Answers of the permission callback that approve a call.
_APPROVALS = frozenset({"once", "always", "allow", "approved", "yes"})
#: Native tools a read-only explore agent may never run.
_EXPLORE_DENIED = frozenset({"Write", "Edit", "NotebookEdit"})
_NO_NATIVE_HOOK = "Native permission request has no matching OpenCuria hook"
_UNMAPPED_SUBAGENT = "Unmapped Claude subagent identity"


@dataclass(frozen=True)
class ToolPolicy:
    """The registry, rules and agent scope a run's tool calls are judged by."""

    tools: ToolRegistry
    evaluator: PermissionEvaluator
    agent: AgentDefinition
    mode: str
    max_depth: int


@dataclass(frozen=True)
class _PermissionRequest:
    """One ``can_use_tool`` callback matched to its PreToolUse hook state."""

    source_name: str
    arguments: dict[str, Any]
    call_id: str
    is_mcp: bool
    #: Registry tool of a managed MCP call ("" for native tools).
    registry_name: str
    #: The hook's event state of the call ({} when the hook never saw it).
    state: dict[str, Any]

    @property
    def policy_source(self) -> str:
        """Return the name OpenCuria policy evaluates."""
        return self.registry_name if self.is_mcp else self.source_name

    @property
    def native_edit(self) -> bool:
        """Return whether this is a native file edit that needs a snapshot."""
        return not self.is_mcp and self.source_name in {"Write", "Edit"}


@dataclass(frozen=True)
class _CallScope:
    """The agent a permission request runs under."""

    parent_id: str | None
    agent: AgentDefinition
    depth: int


@dataclass
class _Verdict:
    """Policy decision on a request and its redaction-safe labels."""

    decision: str
    tool: str
    action: str
    title: str
    permission_action: str


class PermissionBridge:
    """Gate native/MCP tools and correlate SDK MCP dispatch IDs."""

    def __init__(
        self,
        policy: ToolPolicy,
        *,
        options: RunOptions,
        engine: ClaudeEnginePort | None = None,
    ) -> None:
        self.tools, self.evaluator = policy.tools, policy.evaluator
        self.agent, self.mode = policy.agent, policy.mode
        self.max_depth, self.options, self.engine = policy.max_depth, options, engine
        self._mcp_calls: dict[tuple[str, str], deque[str]] = defaultdict(deque)
        self._queued_call_ids: set[str] = set()
        self._authorized_call_ids: set[str] = set()
        self._call_ready: dict[str, asyncio.Event] = {}
        self._claimed_call_ids: set[str] = set()
        self._mcp_lock = asyncio.Lock()

    @staticmethod
    def canonical_args(arguments: dict[str, Any]) -> str:
        """Serialize arguments for deterministic MCP callback correlation."""
        return json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)

    def queue_mcp_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        call_id: str,
        *,
        authorized: bool = True,
    ) -> None:
        """Record a hook-checked MCP call, preserving duplicate order."""
        if not call_id or call_id in self._queued_call_ids:
            return
        key = (tool_name, self.canonical_args(arguments))
        self._mcp_calls[key].append(call_id)
        self._queued_call_ids.add(call_id)
        self._call_ready[call_id] = asyncio.Event()
        if authorized:
            self._authorized_call_ids.add(call_id)

    def has_queued_mcp_call(
        self, tool_name: str, arguments: dict[str, Any], call_id: str
    ) -> bool:
        """Check exact pending identity without authorizing the MCP call."""
        return call_id in self._mcp_calls.get(
            (tool_name, self.canonical_args(arguments)), ()
        )

    def authorize_mcp_call(
        self, tool_name: str, arguments: dict[str, Any], call_id: str
    ) -> bool:
        """Authorize one exact pending ASK call after user approval."""
        key = (tool_name, self.canonical_args(arguments))
        if call_id not in self._mcp_calls.get(key, ()):
            return False
        self._authorized_call_ids.add(call_id)
        ready = self._call_ready.get(call_id)
        if ready is not None:
            ready.set()
        return True

    async def _claim_queued_call(self, key: tuple[str, str], call_id: str) -> bool:
        """Atomically claim one exact allowed call."""
        async with self._mcp_lock:
            pending = self._mcp_calls.get(key)
            if (
                not pending
                or call_id not in pending
                or call_id in self._claimed_call_ids
                or call_id not in self._authorized_call_ids
            ):
                return False
            pending.remove(call_id)
            self._queued_call_ids.discard(call_id)
            self._authorized_call_ids.discard(call_id)
            self._call_ready.pop(call_id, None)
            self._claimed_call_ids.add(call_id)
            if not pending:
                self._mcp_calls.pop(key, None)
            return True

    async def take_mcp_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        preferred_call_id: str = "",
    ) -> str | None:
        """Wait for and consume one exact hook-approved MCP call.

        A call that still awaits the user's approval is waited for up to
        :data:`MCP_APPROVAL_WAIT_SECONDS`.
        """
        key = (tool_name, self.canonical_args(arguments))
        deadline = asyncio.get_running_loop().time() + MCP_APPROVAL_WAIT_SECONDS
        while True:
            async with self._mcp_lock:
                pending = self._mcp_calls.get(key)
                if not pending:
                    return None
                call_id = preferred_call_id or pending[0]
                if call_id not in pending or call_id in self._claimed_call_ids:
                    return None
                ready = (
                    None
                    if call_id in self._authorized_call_ids
                    else self._call_ready.setdefault(call_id, asyncio.Event())
                )
            if ready is None:
                return call_id if await self._claim_queued_call(key, call_id) else None
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            try:
                await asyncio.wait_for(ready.wait(), timeout=remaining)
            except TimeoutError:
                return None

    def discard_mcp_call(self, call_id: str) -> None:
        """Remove a denied or failed call from all pending queues."""
        for key, pending in tuple(self._mcp_calls.items()):
            if call_id in pending:
                pending.remove(call_id)
                if not pending:
                    self._mcp_calls.pop(key, None)
        self._queued_call_ids.discard(call_id)
        self._authorized_call_ids.discard(call_id)
        self._claimed_call_ids.discard(call_id)
        ready = self._call_ready.pop(call_id, None)
        if ready is not None:
            ready.set()

    def _safe_projection(
        self, result: tuple[str, str, str, str]
    ) -> tuple[str, str, str, str]:
        """Redact callback-visible action/title while preserving policy."""
        secrets = self.engine.event_secrets() if self.engine is not None else ()
        return (
            result[0],
            result[1],
            redact_action(result[2], secrets),
            redact_title(result[3], secrets),
        )

    def decide(
        self,
        source_name: str,
        arguments: dict[str, Any],
        *,
        agent: AgentDefinition | None = None,
        depth: int = 0,
    ) -> tuple[str, str, str, str]:
        """Evaluate effective agent, permission rules and nesting depth."""
        engine = self.engine
        if engine is not None and not source_name.startswith("mcp__"):
            arguments = engine.event_arguments(source_name, arguments)
        raw_arguments = dict(arguments)
        effective_agent = agent or self.agent
        scope = ToolScope(
            tools=self.tools,
            agent=effective_agent,
            evaluator=self.evaluator,
            mode=self.mode,
            depth=depth,
            max_depth=self.max_depth,
            selected_skills=(
                sorted(engine.managed_skill_names) if engine is not None else []
            ),
            # Workflow is a root-only tool of ultracode runs.
            ultracode=engine is not None
            and engine.ultracode
            and depth == self.options.depth,
            cwd=engine.cwd if engine is not None else None,
            guest=guest_of(engine.accessor if engine is not None else None),
        )
        result = decide_tool(source_name, arguments, scope)
        if effective_agent.name == "explore":
            result = self._explore_decision(
                source_name, raw_arguments, effective_agent, result
            )
        return self._safe_projection(result)

    def _explore_decision(
        self,
        source_name: str,
        arguments: dict[str, Any],
        agent: AgentDefinition,
        result: tuple[str, str, str, str],
    ) -> tuple[str, str, str, str]:
        """Narrow a decision to what read-only explore agents may do."""
        _decision, tool, action, title = result
        if source_name in {"Task", "Agent"}:
            return DENY, tool, action, "Explore agents cannot delegate"
        if source_name in {"WebFetch", "WebSearch"}:
            permission_key = "webfetch" if source_name == "WebFetch" else "websearch"
            decision = self.evaluator.for_agent(agent.permissions).evaluate(
                permission_key, action, mode=self.mode
            )
            return decision, tool, action, title
        if source_name == "Bash" and not shell_command_is_explore_safe(
            str(arguments.get("command") or "")
        ):
            return DENY, tool, action, "Explore agents cannot mutate files"
        if source_name.startswith("mcp__"):
            # MCP annotations are not a trustworthy read-only contract.
            return DENY, tool, action, "Explore agents cannot use MCP tools"
        return result

    async def approval_gate(
        self,
        registry_name: str,
        arguments: dict[str, Any],
        decision: str,
        action: str,
        title: str,
    ) -> tuple[str, str, str] | None:
        """Turn an allowed managed MCP call into an ask when its tool says so.

        Returns ``(decision, action, title)`` for a call that needs the
        user's approval, else None. Denials stay denials.
        """
        if decision == DENY or registry_name not in self.tools:
            return None
        reason = await self.tools.get(registry_name).approval_reason(dict(arguments))
        if not reason:
            return None
        return ASK, approval_action(action, reason), approval_title(title, reason)

    def action_scope(
        self,
        source_name: str,
        arguments: dict[str, Any],
        *,
        display_action: str,
    ) -> str:
        """Return a redaction-safe exact identity for this tool action."""
        engine = self.engine
        if source_name in NATIVE_TOOL_KEYS and not source_name.startswith("mcp__"):
            _event_tool, _key, raw_action = tool_identity(
                source_name,
                arguments,
                self.tools,
                cwd=engine.cwd if engine is not None else None,
                guest=guest_of(engine.accessor if engine is not None else None),
            )
        else:
            _event_tool, _key, raw_action = registry_tool_identity(
                source_name, arguments, self.tools
            )
        return permission_scope(raw_action, display_action)

    def scope(
        self, engine: SubagentIdentities, hook_input: Mapping[str, object]
    ) -> tuple[str | None, AgentDefinition, int]:
        """Resolve SDK-confirmed child identity; otherwise keep root scope."""
        agent_id = str(hook_input.get("agent_id") or "")
        if not agent_id:
            return None, self.agent, self.options.depth
        if agent_id not in engine.agent_parent_tool:
            raise ValueError("Unknown Claude subagent identity")
        parent = str(engine.agent_parent_tool.get(agent_id) or "")
        raw_type = str(engine.agent_type_raw.get(agent_id) or "")
        try:
            child = get_agent(canonical_subagent_type(raw_type))
        except (KeyError, ValueError) as exc:
            raise ValueError("Unknown Claude subagent type") from exc
        depth = engine.agent_depth.get(agent_id)
        if child.name not in {"explore", "general"} or not parent or depth is None:
            raise ValueError(_UNMAPPED_SUBAGENT)
        # Task/Agent's native CLI call may complete before its asynchronous
        # child does. Trust only the SDK-mapped, still-live child, with its
        # original depth; completed or invented children still fail closed.
        if agent_id in engine.finished_subtasks or (
            parent not in engine.tool_events and agent_id not in engine.started_subtasks
        ):
            raise ValueError("Claude subagent parent call is unavailable")
        return parent, child, depth

    @staticmethod
    def hook_decision(
        decision: Literal["allow", "deny", "ask"], reason: str = ""
    ) -> SyncHookJSONOutput:
        """Build SDK-compatible PreToolUse output."""
        output: PreToolUseHookSpecificOutput = {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
        }
        if reason:
            output["permissionDecisionReason"] = reason[:500]
        return {"hookSpecificOutput": output}

    async def can_use_tool(
        self,
        engine: ClaudeEnginePort,
        source_name: str,
        arguments: dict[str, Any],
        context: ToolPermissionContext,
    ) -> PermissionResult:
        """Resolve native SDK ask requests through OpenCuria's permission gate."""
        request = self._request(engine, source_name, arguments, context)
        early = self._hook_check(engine, request)
        if early is not None:
            return early
        scope = await self._call_scope(engine, request, context)
        if isinstance(scope, PermissionResultDeny):
            return scope
        verdict = await self._evaluate(engine, request, scope)
        if verdict.decision == DENY:
            await self._refuse(
                engine, request, scope, "Denied by OpenCuria permissions"
            )
            return PermissionResultDeny(message="Denied by OpenCuria permissions")
        if verdict.decision != ASK:
            return await self._allow_decided(engine, request, scope)
        return await self._ask(engine, request, scope, verdict)

    async def _ask(
        self,
        engine: ClaudeEnginePort,
        request: _PermissionRequest,
        scope: _CallScope,
        verdict: _Verdict,
    ) -> PermissionResult:
        """Settle an ask: start the call once approved, else refuse it."""
        if not request.call_id:
            return PermissionResultDeny(message="Permission request has no call id")
        if not await self._approved(engine, request, scope, verdict):
            self.discard_mcp_call(request.call_id)
            await self._refuse(engine, request, scope, "Denied by user")
            return PermissionResultDeny(message="Denied by user")
        return await self._start_approved(engine, request, scope)

    @staticmethod
    def _request(
        engine: ClaudeEnginePort,
        source_name: str,
        arguments: dict[str, Any],
        context: ToolPermissionContext,
    ) -> _PermissionRequest:
        """Match a permission callback to the hook state of its call."""
        wire = managed_wire_name(source_name)
        is_mcp = wire is not None
        call_id = str(context.tool_use_id or getattr(context, "toolUseID", None) or "")
        if not call_id and is_mcp:
            call_id = claude_code_call_id(mcp_request_metadata())
        return _PermissionRequest(
            source_name=source_name,
            arguments=(
                dict(arguments)
                if is_mcp
                else engine.event_arguments(source_name, arguments)
            ),
            call_id=call_id,
            is_mcp=is_mcp,
            registry_name=(
                engine.wire_to_registry.get(wire, wire) if wire is not None else ""
            ),
            state=engine.tool_events.get(call_id, {}),
        )

    def _hook_check(
        self, engine: ClaudeEnginePort, request: _PermissionRequest
    ) -> PermissionResult | None:
        """Refuse requests without a matching hook; settle hook-allowed MCP calls."""
        state = request.state
        if not request.is_mcp:
            if self._matches_native_hook(engine, request):
                return None
            return PermissionResultDeny(message=_NO_NATIVE_HOOK)
        if not request.call_id or not state:
            return PermissionResultDeny(
                message="MCP permission request has no matching OpenCuria hook"
            )
        if state.get("permission_decision") == "allow":
            return PermissionResultAllow()
        if state.get("permission_decision") != "ask" or not self.has_queued_mcp_call(
            request.registry_name, request.arguments, request.call_id
        ):
            return PermissionResultDeny(message="MCP call was not approved")
        return None

    @staticmethod
    def _matches_native_hook(
        engine: ClaudeEnginePort, request: _PermissionRequest
    ) -> bool:
        """Return whether a native request is the exact call its hook decided."""
        state = request.state
        expected = engine.tool_arguments.get(request.call_id)
        if not request.call_id or not state or expected is None:
            return False
        return (
            state.get("source_tool") == request.source_name
            and state.get("permission_decision") in {"ask", "allow"}
            and engine.event_arguments(request.source_name, expected)
            == request.arguments
        )

    async def _call_scope(
        self,
        engine: ClaudeEnginePort,
        request: _PermissionRequest,
        context: ToolPermissionContext,
    ) -> _CallScope | PermissionResultDeny:
        """Resolve the agent the call runs under; refuse identity mismatches."""
        state = request.state
        hook_agent_id = str(context.agent_id or "")
        state_agent_id = str(state.get("agent_id") or "")
        if hook_agent_id and state_agent_id and hook_agent_id != state_agent_id:
            return PermissionResultDeny(message="Claude subagent identity mismatch")
        try:
            parent_id, scoped_agent, depth = self.scope(
                engine, {"agent_id": hook_agent_id or state_agent_id}
            )
        except ValueError:
            if request.call_id:
                self.discard_mcp_call(request.call_id)
                await engine.finish_tool_error(
                    request.call_id, _UNMAPPED_SUBAGENT, parent_id=None
                )
            return PermissionResultDeny(message=_UNMAPPED_SUBAGENT)
        if not request.is_mcp and state.get("parent_tool_use_id") != parent_id:
            return PermissionResultDeny(message="Claude subagent parent scope mismatch")
        try:
            agent = (
                get_agent(str(state["agent_name"]))
                if state.get("agent_name")
                else scoped_agent
            )
        except KeyError:
            agent = scoped_agent
        return _CallScope(parent_id, agent, depth)

    async def _evaluate(
        self,
        engine: ClaudeEnginePort,
        request: _PermissionRequest,
        scope: _CallScope,
    ) -> _Verdict:
        """Apply policy, the explore rules and MCP tool approvals."""
        decision, tool, action, title = self.decide(
            request.policy_source,
            request.arguments,
            agent=scope.agent,
            depth=scope.depth,
        )
        verdict = _Verdict(
            decision=DENY if self._explore_denied(request, scope.agent) else decision,
            tool=tool,
            action=action,
            title=title,
            permission_action=self.action_scope(
                request.policy_source,
                request.arguments,
                display_action=redact_action(action, engine.event_secrets()),
            ),
        )
        if not request.is_mcp:
            return verdict
        gated = await self.approval_gate(
            request.registry_name,
            request.arguments,
            verdict.decision,
            verdict.action,
            verdict.title,
        )
        if gated is not None:
            verdict.decision, verdict.action, verdict.title = gated
            verdict.permission_action = permission_scope(
                verdict.action, redact_action(verdict.action, engine.event_secrets())
            )
        return verdict

    @staticmethod
    def _explore_denied(request: _PermissionRequest, agent: AgentDefinition) -> bool:
        """Return whether a read-only explore agent may never run the call."""
        if agent.name != "explore":
            return False
        command = str(request.arguments.get("command") or "")
        return (
            request.is_mcp
            or request.source_name in _EXPLORE_DENIED
            or (
                request.source_name == "Bash"
                and not shell_command_is_explore_safe(command)
            )
        )

    @staticmethod
    async def _refuse(
        engine: ClaudeEnginePort,
        request: _PermissionRequest,
        scope: _CallScope,
        reason: str,
    ) -> None:
        """Close a refused call as a tool error."""
        if not request.is_mcp:
            engine.clear_native_snapshot(request.call_id)
        if request.call_id:
            await engine.finish_tool_error(
                request.call_id, reason, parent_id=scope.parent_id
            )

    @staticmethod
    async def _allow_decided(
        engine: ClaudeEnginePort, request: _PermissionRequest, scope: _CallScope
    ) -> PermissionResult:
        """Settle a call policy allows without asking the user."""
        if request.is_mcp:
            if request.state.get("permission_decision") == "allow":
                return PermissionResultAllow()
            return PermissionResultDeny(message="MCP call lacks a PreToolUse decision")
        if request.call_id:
            if request.native_edit:
                await engine.native_pre_tool(
                    request.call_id, request.source_name, arguments=request.arguments
                )
            await engine.start_tool(request.call_id, parent_id=scope.parent_id)
        return PermissionResultAllow()

    async def _approved(
        self,
        engine: ClaudeEnginePort,
        request: _PermissionRequest,
        scope: _CallScope,
        verdict: _Verdict,
    ) -> bool:
        """Return the user's (or the run's standing) approval of an ask."""
        options = self.options
        action_key = (verdict.tool, verdict.permission_action)
        rememberable = not request.is_mcp and scope.agent.name != "explore"
        if scope.agent.name != "explore" and (
            options.auto_approve
            or (rememberable and action_key in options.once_approved)
        ):
            return True
        if options.on_permission is None:
            return False
        secrets = engine.event_secrets()
        extra = (
            {"permission_action": verdict.permission_action}
            if is_permission_scope(verdict.permission_action)
            else {}
        )
        try:
            pending = options.on_permission(
                tool=verdict.tool,
                action=redact_action(verdict.action, secrets),
                title=redact_title(verdict.title, secrets),
                call_id=request.call_id,
                key="permission",
                **extra,
            )
            timeout = options.permission_timeout
            response = (
                await asyncio.wait_for(pending, timeout)
                if timeout is not None and timeout > 0
                else await pending
            )
        except TimeoutError:
            response = "reject"
        approved = str(response or "").strip().lower() in _APPROVALS
        if approved and rememberable:
            options.once_approved.add(action_key)
        return approved

    async def _start_approved(
        self,
        engine: ClaudeEnginePort,
        request: _PermissionRequest,
        scope: _CallScope,
    ) -> PermissionResult:
        """Authorize and start a call the user approved."""
        call_id = request.call_id
        if request.is_mcp:
            if not self.authorize_mcp_call(
                request.registry_name, request.arguments, call_id
            ):
                self.discard_mcp_call(call_id)
                message = "MCP permission approval did not match the call"
                await engine.finish_tool_error(
                    call_id, message, parent_id=scope.parent_id
                )
                return PermissionResultDeny(message=message)
            request.state["permission_decision"] = "allow"
        elif request.native_edit:
            await engine.native_pre_tool(
                call_id, request.source_name, arguments=request.arguments
            )
        if not request.is_mcp and request.source_name in {"Task", "Agent"}:
            engine.pending_task_tool_ids.add(call_id)
        await engine.start_tool(call_id, parent_id=scope.parent_id)
        return PermissionResultAllow()


__all__ = ["MCP_APPROVAL_WAIT_SECONDS", "PermissionBridge", "ToolPolicy"]
