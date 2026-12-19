"""Claude Code tool and subagent lifecycle hooks backed by OpenCuria policy."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from claude_agent_sdk import HookMatcher
from claude_agent_sdk.types import HookContext, HookEvent, SyncHookJSONOutput

from apps.harness.agents.definitions import AgentDefinition
from apps.harness.engines.shared.shellpolicy import shell_command_is_explore_safe
from apps.harness.permissions.evaluator import ASK, DENY
from apps.harness.permissions.scopes import is_permission_scope, permission_scope
from apps.harness.permissions.vocabulary import (
    DELEGATION_TOOLS,
    EXPLORE_FILE_TOOLS,
    UNMAPPED_SUBAGENT,
)
from apps.harness.redaction import redact_action, redact_arguments, redact_title

from .events import WORKFLOW_AGENT_TYPE, ClaudeEventNormalizer, StepState
from .permissionbridge import PermissionBridge
from .policy import NATIVE_TOOL_KEYS
from .ports import ClaudeEnginePort
from .servers import managed_wire_name

#: Native tools a read-only explore agent may never run.
_EXPLORE_DENIED = EXPLORE_FILE_TOOLS | DELEGATION_TOOLS
#: Native tools that need the CLI's own UI; OpenCuria never allows them.
_HOST_UI_TOOLS = frozenset({"ExitPlanMode", "AskUserQuestion"})


def _text(fields: Mapping[str, object], key: str) -> str:
    """Return a hook input field as text ("" when absent)."""
    return str(fields.get(key) or "")


def _call_id(fields: Mapping[str, object], tool_use_id: str | None) -> str:
    """Return the tool call id of a hook invocation."""
    return str(tool_use_id or fields.get("tool_use_id") or "")


@dataclass(frozen=True)
class _ToolCall:
    """One PreToolUse request resolved to OpenCuria tool names."""

    call_id: str
    #: Tool name exactly as the CLI sent it.
    wire: str
    #: Native tool name, or the wire name of a managed MCP tool.
    source: str
    registry_source: str
    is_mcp: bool
    arguments: dict[str, Any]

    @property
    def policy_source(self) -> str:
        """Return the name OpenCuria policy evaluates."""
        return self.registry_source if self.is_mcp else self.source


@dataclass(frozen=True)
class _Scope:
    """The agent a tool call runs under."""

    #: Parent Task/Agent call of a subagent call (None at the root).
    parent: str | None
    agent: AgentDefinition
    depth: int
    agent_id: str


@dataclass
class _Decision:
    """OpenCuria's decision on one tool call and its redaction-safe labels."""

    decision: str
    event_tool: str
    action: str
    title: str
    safe_action: str
    permission_action: str


class ClaudeToolHooks:
    """PreToolUse/PostToolUse/Subagent hooks of one Claude run.

    Hooks project tool lifecycles into harness events on *engine* and gate
    every call through *bridge* before Claude Code may run it.
    """

    def __init__(self, bridge: PermissionBridge, engine: ClaudeEnginePort) -> None:
        self.bridge = bridge
        self.engine = engine

    def matchers(self) -> dict[HookEvent, list[HookMatcher]]:
        """Return the SDK hook matchers for this run."""
        return {
            # A failing gate must block: otherwise the CLI treats it as "no
            # decision" and runs natively auto-allowed tools such as Read. The
            # SDK refuses to start against a CLI that cannot honor this.
            "PreToolUse": [
                HookMatcher(
                    matcher=None,
                    hooks=[self.pre_tool_use],
                    timeout=120,
                    on_failure="block",
                )
            ],
            "PostToolUse": [
                HookMatcher(matcher=None, hooks=[self.post_tool_use], timeout=120)
            ],
            "PostToolUseFailure": [
                HookMatcher(matcher=None, hooks=[self.post_tool_failure], timeout=120)
            ],
            "SubagentStart": [
                HookMatcher(matcher=None, hooks=[self.subagent_start], timeout=30)
            ],
            "SubagentStop": [
                HookMatcher(matcher=None, hooks=[self.subagent_stop], timeout=30)
            ],
        }

    async def pre_tool_use(
        self,
        hook_input: Mapping[str, object],
        tool_use_id: str | None,
        _context: HookContext | None,
    ) -> SyncHookJSONOutput:
        """Decide a tool call and project it as queued (and started if allowed)."""
        fields = hook_input
        call = self._resolve_call(fields, tool_use_id)
        try:
            parent, agent, depth = self.bridge.scope(self.engine, fields)
        except ValueError:
            if call.call_id:
                self.bridge.discard_mcp_call(call.call_id)
                await self.engine.finish_tool_error(
                    call.call_id, UNMAPPED_SUBAGENT, parent_id=None
                )
            return self.bridge.hook_decision("deny", UNMAPPED_SUBAGENT)
        if not call.call_id:
            return self.bridge.hook_decision("deny", "Missing OpenCuria tool call id")
        # Keep stream order: text and reasoning streamed before this call
        # must be projected before any of its tool events.
        await self.engine.await_tool_projection(call.call_id, parent)
        scope = _Scope(parent, agent, depth, _text(fields, "agent_id"))
        decision = await self._decide(call, scope)
        await self._project(call, scope, decision)
        return await self._settle(call, scope, decision.decision)

    def _resolve_call(
        self, fields: Mapping[str, object], tool_use_id: str | None
    ) -> _ToolCall:
        """Map the CLI's tool name to the native or registry tool."""
        wire = _text(fields, "tool_name")
        managed = managed_wire_name(wire)
        source = managed if managed is not None else wire
        arguments = fields.get("tool_input")
        return _ToolCall(
            call_id=_call_id(fields, tool_use_id),
            wire=wire,
            source=source,
            registry_source=self.engine.wire_to_registry.get(source, source),
            is_mcp=managed is not None,
            arguments=dict(arguments) if isinstance(arguments, dict) else {},
        )

    async def _decide(self, call: _ToolCall, scope: _Scope) -> _Decision:
        """Evaluate policy, the explore/skill/host-UI rules and tool approvals."""
        secrets = self.engine.event_secrets()
        verdict, event_tool, action, title = self.bridge.decide(
            call.policy_source, call.arguments, agent=scope.agent, depth=scope.depth
        )
        safe_action = redact_action(action, secrets)
        decision = _Decision(
            decision=DENY if self._always_denied(call, scope.agent) else verdict,
            event_tool=event_tool,
            action=action,
            title=title,
            safe_action=safe_action,
            permission_action=self.bridge.action_scope(
                call.policy_source, call.arguments, display_action=safe_action
            ),
        )
        if not call.is_mcp:
            return decision
        gated = await self.bridge.approval_gate(
            call.registry_source,
            call.arguments,
            decision.decision,
            decision.action,
            decision.title,
        )
        if gated is not None:
            decision.decision, decision.action, decision.title = gated
            decision.safe_action = redact_action(decision.action, secrets)
            decision.permission_action = permission_scope(
                decision.action, decision.safe_action
            )
        return decision

    def _always_denied(self, call: _ToolCall, agent: AgentDefinition) -> bool:
        """Return whether a call is denied regardless of permission rules."""
        if agent.name == "explore" and (
            call.is_mcp
            or call.source in _EXPLORE_DENIED
            or (call.source == "Bash" and not self._explore_safe_shell(call))
        ):
            return True
        if call.is_mcp:
            return False
        if call.source == "Skill":
            skill = str(call.arguments.get("skill", "") or "")
            return (
                agent.name == "explore" or skill not in self.engine.managed_skill_names
            )
        return call.source in _HOST_UI_TOOLS

    @staticmethod
    def _explore_safe_shell(call: _ToolCall) -> bool:
        """Return whether a Bash call is read-only enough for explore agents."""
        return shell_command_is_explore_safe(str(call.arguments.get("command") or ""))

    async def _project(
        self, call: _ToolCall, scope: _Scope, decision: _Decision
    ) -> None:
        """Record the call's event state and publish it as queued once."""
        engine = self.engine
        early_queued = call.call_id in engine.early_queued_calls
        if call.call_id in engine.tool_events and not early_queued:
            return
        await engine.flush_stream_redactors(parent=scope.parent or "")
        secrets = engine.event_secrets()
        safe_args = redact_arguments(
            engine.event_arguments(call.source, call.arguments), secrets
        )
        safe_title = redact_title(decision.title, secrets)
        step = (
            engine.step_states.setdefault(scope.parent or "", StepState()).step
            if early_queued
            else await engine.start_new_step(scope.parent)
        )
        engine.tool_events[call.call_id] = {
            "tool": decision.event_tool,
            "source_tool": call.wire,
            "registry_tool": call.registry_source,
            "policy_source": call.policy_source,
            "event_arguments": safe_args,
            "title": safe_title,
            "step": step,
            "parent_tool_use_id": scope.parent,
            "agent_name": scope.agent.name,
            "agent_id": scope.agent_id,
            "depth": scope.depth,
            "permission_decision": decision.decision,
            "permission_scope": decision.permission_action,
            "permission_scope_is_opaque": is_permission_scope(
                decision.permission_action
            ),
            "started": False,
        }
        engine.tool_arguments[call.call_id] = dict(call.arguments)
        if early_queued:
            engine.early_queued_calls.pop(call.call_id, None)
            return
        await engine.publish(
            {
                "type": "tool_queued",
                "step": step,
                "call_id": call.call_id,
                "tool": decision.event_tool,
                "title": safe_title,
                "arguments": json.dumps(safe_args, ensure_ascii=False),
                "metadata": {
                    "source_tool": call.wire,
                    "registry_tool": call.registry_source,
                },
            },
            parent_tool_use_id=scope.parent,
        )

    async def _settle(
        self, call: _ToolCall, scope: _Scope, decision: str
    ) -> SyncHookJSONOutput:
        """Deny, hand the decision to the permission callback, or start the call."""
        bridge, engine = self.bridge, self.engine
        is_task_call = call.source in DELEGATION_TOOLS
        if is_task_call and decision not in {DENY, ASK}:
            engine.pending_task_tool_ids.add(call.call_id)
        if decision == DENY:
            engine.pending_task_tool_ids.discard(call.call_id)
            engine.clear_native_snapshot(call.call_id)
            reason = (
                "Read-only explore agents cannot use this tool"
                if scope.agent.name == "explore"
                else "Denied by OpenCuria permissions"
            )
            bridge.discard_mcp_call(call.call_id)
            await engine.finish_tool_error(call.call_id, reason, parent_id=scope.parent)
            return bridge.hook_decision("deny", reason)
        if call.is_mcp and call.registry_source in bridge.tools:
            bridge.queue_mcp_call(
                call.registry_source,
                call.arguments,
                call.call_id,
                authorized=decision != ASK,
            )
        if decision == ASK or (
            bridge.mode == "plan"
            and not call.is_mcp
            and call.source in NATIVE_TOOL_KEYS
        ):
            # Since CLI 2.1.299, a hook allow in Plan can fall through to its
            # auto-mode classifier instead of the host. Ask routes to our
            # paired callback; preserve the actual OpenCuria decision so an
            # allowed action does not become a new user approval prompt.
            return bridge.hook_decision("ask", "OpenCuria permission decision required")
        if not call.is_mcp and call.source in {"Write", "Edit"}:
            await engine.native_pre_tool(
                call.call_id, call.source, arguments=call.arguments
            )
        await engine.start_tool(call.call_id, parent_id=scope.parent)
        return bridge.hook_decision("allow")

    async def post_tool_use(
        self,
        hook_input: Mapping[str, object],
        tool_use_id: str | None,
        _context: HookContext | None,
    ) -> SyncHookJSONOutput:
        """Complete a tool call with its OpenCuria or native result."""
        fields = hook_input
        engine = self.engine
        call_id = _call_id(fields, tool_use_id)
        state = engine.tool_events.get(call_id)
        if state is None:
            return {}
        engine.pending_task_tool_ids.discard(call_id)
        result = engine.tool_results.pop(call_id, None)
        response = fields.get("tool_response")
        output = ClaudeEventNormalizer.tool_output(
            result.output if result is not None else response
        )
        self.bridge.discard_mcp_call(call_id)
        parent = state.get("parent_tool_use_id")
        if result is not None and result.metadata.get("is_error"):
            await engine.finish_tool_error(call_id, output, parent_id=parent)
            return {}
        await engine.finish_tool_completed(
            call_id,
            output,
            parent_id=parent,
            attachments=(
                list(result.attachments or [])
                if result
                else ClaudeEventNormalizer.tool_attachments(response)
            ),
        )
        if state.get("tool") == "todowrite":
            await engine.send_todos(parent)
        return {}

    async def post_tool_failure(
        self,
        hook_input: Mapping[str, object],
        tool_use_id: str | None,
        _context: HookContext | None,
    ) -> SyncHookJSONOutput:
        """Close a tool call the CLI reports as failed."""
        fields = hook_input
        engine = self.engine
        call_id = _call_id(fields, tool_use_id)
        state = engine.tool_events.get(call_id)
        if state is None:
            return {}
        engine.pending_task_tool_ids.discard(call_id)
        self.bridge.discard_mcp_call(call_id)
        error = redact_action(
            _text(fields, "error") or "Claude tool failed", engine.event_secrets()
        )
        await engine.finish_tool_error(
            call_id, error, parent_id=state.get("parent_tool_use_id")
        )
        return {}

    async def subagent_start(
        self,
        hook_input: Mapping[str, object],
        tool_use_id: str | None,
        _context: HookContext | None,
    ) -> SyncHookJSONOutput:
        """Admit a subagent under the Task/Agent call that started it."""
        fields = hook_input
        engine = self.engine
        agent_id = _text(fields, "agent_id")
        if _text(fields, "agent_type") == WORKFLOW_AGENT_TYPE:
            # Workflow agents have no Task call; never guess one for them.
            await engine.start_workflow_agent(agent_id)
            return {}
        parent_tool = str(tool_use_id or engine.agent_parent_tool.get(agent_id) or "")
        if not parent_tool:
            parent_tool = await self._pending_task_parent()
            if parent_tool is None:
                return {}
        await engine.start_subtask(
            agent_id,
            parent_tool,
            _text(fields, "description"),
            agent_type=_text(fields, "agent_type"),
        )
        return {}

    async def _pending_task_parent(self) -> str | None:
        """Return the only pending Task call ("" if none), or None if ambiguous.

        Every ambiguous task call is retired without guessing which child
        belongs to which parent tool invocation.
        """
        engine = self.engine
        pending = engine.pending_task_tool_ids
        if len(pending) == 1:
            candidate = next(iter(pending))
            if candidate in engine.tool_events:
                return candidate
            pending.discard(candidate)
            return ""
        if not pending:
            return ""
        for call_id in tuple(pending):
            pending.discard(call_id)
            state = engine.tool_events.get(call_id)
            if state is not None:
                await engine.finish_tool_error(
                    call_id,
                    "Subagent task correlation is ambiguous",
                    parent_id=state.get("parent_tool_use_id"),
                )
        return None

    async def subagent_stop(
        self,
        hook_input: Mapping[str, object],
        _tool_use_id: str | None,
        _context: HookContext | None,
    ) -> SyncHookJSONOutput:
        """Remember a stop request; the SDK task update supplies final status."""
        fields = hook_input
        agent_id = _text(fields, "agent_id")
        if agent_id:
            self.engine.stopped_subagents.add(agent_id)
        return {}
