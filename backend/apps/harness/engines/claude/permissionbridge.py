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
from apps.harness.permissions.evaluator import (
    ALLOW,
    ASK,
    DENY,
    PermissionEvaluator,
)
from apps.harness.permissions.scopes import is_permission_scope, permission_scope
from apps.harness.permissions.vocabulary import (
    APPROVAL_ANSWERS,
    DELEGATION_TOOLS,
    UNMAPPED_SUBAGENT,
)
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

_NO_HOOK = "Permission request has no matching OpenCuria hook"


@dataclass(frozen=True)
class ToolPolicy:
    """The registry, rules and agent scope a run's tool calls are judged by."""

    tools: ToolRegistry
    evaluator: PermissionEvaluator
    agent: AgentDefinition
    mode: str
    max_depth: int


@dataclass(frozen=True)
class PermissionAsk:
    """What the user is asked about one call."""

    call_id: str
    tool: str
    action: str
    title: str
    permission_action: str
    #: An answer counts for later calls of the same action in this run.
    rememberable: bool
    #: Runs that approve everything skip the question.
    waivable: bool
    #: The user was asked for the call before, maybe in another worker.
    repeated: bool = False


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
        #: Allowed MCP calls the CLI has yet to make, by tool and arguments.
        self._mcp_calls: dict[tuple[str, str], deque[str]] = defaultdict(deque)
        #: Why the user's answer refused a call the CLI still asks for.
        self._refusals: dict[str, str] = {}

    @staticmethod
    def canonical_args(arguments: dict[str, Any]) -> str:
        """Serialize arguments for deterministic MCP callback correlation."""
        return json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)

    def queue_mcp_call(
        self, tool_name: str, arguments: dict[str, Any], call_id: str
    ) -> None:
        """Record an allowed MCP call, preserving duplicate order."""
        pending = self._mcp_calls[(tool_name, self.canonical_args(arguments))]
        if call_id and call_id not in pending:
            pending.append(call_id)

    def take_mcp_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        preferred_call_id: str = "",
    ) -> str | None:
        """Consume one exact call that was allowed before; no call runs twice."""
        key = (tool_name, self.canonical_args(arguments))
        pending = self._mcp_calls.get(key)
        if not pending:
            return None
        call_id = preferred_call_id or pending[0]
        if call_id not in pending:
            return None
        self.discard_mcp_call(call_id)
        return call_id

    def discard_mcp_call(self, call_id: str) -> None:
        """Remove a taken, denied or failed call from all pending queues."""
        for key, pending in tuple(self._mcp_calls.items()):
            if call_id in pending:
                pending.remove(call_id)
            if not pending:
                self._mcp_calls.pop(key, None)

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
        if source_name in DELEGATION_TOOLS:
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
            raise ValueError(UNMAPPED_SUBAGENT)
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
        decision: Literal["allow", "deny", "ask", "defer"], reason: str = ""
    ) -> SyncHookJSONOutput:
        """Build SDK-compatible PreToolUse output."""
        output: PreToolUseHookSpecificOutput = {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
        }
        if reason:
            output["permissionDecisionReason"] = reason[:500]
        return {"hookSpecificOutput": output}

    async def approved(self, ask: PermissionAsk, secrets: tuple[str, ...]) -> bool:
        """Return the user's (or the run's standing) approval of an ask.

        A *repeated* ask goes on with its own request, which would stay open
        otherwise. The wait may last for days; the turn may leave meanwhile.

        Raises:
            RunPausing: When the turn is leaving this worker.
        """
        options = self.options
        action_key = (ask.tool, ask.permission_action)
        if ask.waivable and options.auto_approve:
            return True
        if (
            ask.rememberable
            and not ask.repeated
            and action_key in options.once_approved
        ):
            return True
        if options.on_permission is None:
            return False
        extra = (
            {"permission_action": ask.permission_action}
            if is_permission_scope(ask.permission_action)
            else {}
        )
        pending = options.on_permission(
            tool=ask.tool,
            action=redact_action(ask.action, secrets),
            title=redact_title(ask.title, secrets),
            call_id=ask.call_id,
            key="permission",
            repeated=ask.repeated,
            **extra,
        )
        timeout = options.permission_timeout
        try:
            response = (
                await asyncio.wait_for(pending, timeout)
                if timeout is not None and timeout > 0
                else await pending
            )
        except TimeoutError:
            response = "reject"
        approved = str(response or "").strip().lower() in APPROVAL_ANSWERS
        if approved and ask.rememberable:
            options.once_approved.add(action_key)
        return approved

    def refuse(self, call_id: str, reason: str) -> None:
        """Remember what the CLI is told once it asks for a refused call."""
        self._refusals[call_id] = reason

    def can_use_tool(
        self,
        engine: ClaudeEnginePort,
        source_name: str,
        arguments: dict[str, Any],
        context: ToolPermissionContext,
    ) -> PermissionResult:
        """Repeat the decision of a call's PreToolUse hook; nothing else passes.

        The CLI asks here for calls whose hook answered ``ask``.
        """
        call_id = str(context.tool_use_id or getattr(context, "toolUseID", None) or "")
        if not call_id and managed_wire_name(source_name) is not None:
            call_id = claude_code_call_id(mcp_request_metadata())
        reason = self._refusals.pop(call_id, "")
        if reason:
            return PermissionResultDeny(message=reason)
        state = engine.tool_events.get(call_id)
        expected = engine.tool_arguments.get(call_id)
        if (
            state is None
            or expected is None
            or state.get("permission_decision") != ALLOW
            or state.get("source_tool") != source_name
            or engine.event_arguments(source_name, expected)
            != engine.event_arguments(source_name, arguments)
        ):
            return PermissionResultDeny(message=_NO_HOOK)
        if str(context.agent_id or "") not in {"", str(state.get("agent_id") or "")}:
            return PermissionResultDeny(message="Claude subagent identity mismatch")
        return PermissionResultAllow()


__all__ = ["PermissionAsk", "PermissionBridge", "ToolPolicy"]
