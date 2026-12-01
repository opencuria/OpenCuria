"""Claude Code tool and subagent lifecycle hooks backed by OpenCuria policy."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from apps.harness.engines.shared.shellpolicy import shell_command_is_explore_safe
from apps.harness.permissions.evaluator import ASK, DENY
from apps.harness.permissions.scopes import is_permission_scope, permission_scope
from apps.harness.redaction import redact_action, redact_arguments, redact_title

from .events import WORKFLOW_AGENT_TYPE, ClaudeEventNormalizer, StepState
from .policy import NATIVE_TOOL_KEYS
from .servers import managed_wire_name

if TYPE_CHECKING:
    from .permissionbridge import PermissionBridge


class ClaudeToolHooks:
    """PreToolUse/PostToolUse/Subagent hooks of one Claude run.

    Hooks project tool lifecycles into harness events on *engine* and gate
    every call through *bridge* before Claude Code may run it.
    """

    def __init__(self, bridge: PermissionBridge, engine: Any) -> None:
        self.bridge = bridge
        self.engine = engine

    def matchers(self) -> dict[str, list[Any]]:
        """Return the SDK hook matchers for this run."""
        from claude_agent_sdk import HookMatcher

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
        self, hook_input: dict[str, Any], tool_use_id: str | None, _context: Any
    ) -> dict[str, Any]:
        bridge, engine = self.bridge, self.engine
        wire = str(hook_input.get("tool_name") or "")
        managed = managed_wire_name(wire)
        source = managed if managed is not None else wire
        registry_source = engine._wire_to_registry.get(source, source)
        is_mcp = managed is not None
        policy_source = registry_source if is_mcp else source
        arguments = hook_input.get("tool_input")
        arguments = arguments if isinstance(arguments, dict) else {}
        call_id = str(tool_use_id or hook_input.get("tool_use_id") or "")
        try:
            parent, agent, depth = bridge.scope(engine, hook_input)
        except ValueError:
            if call_id:
                bridge.discard_mcp_call(call_id)
                await engine._finish_tool_error(
                    call_id,
                    "Unmapped Claude subagent identity",
                    parent_id=None,
                )
            return bridge.hook_decision("deny", "Unmapped Claude subagent identity")
        if not call_id:
            return bridge.hook_decision("deny", "Missing OpenCuria tool call id")
        # Keep stream order: text and reasoning streamed before this call
        # must be projected before any of its tool events.
        await engine._await_tool_projection(call_id, parent)
        is_task_call = source in {"Task", "Agent"}
        decision, event_tool, _action, title = bridge.decide(
            policy_source, arguments, agent=agent, depth=depth
        )
        safe_action = redact_action(_action, engine._event_secrets())
        permission_action = bridge.action_scope(
            policy_source, arguments, display_action=safe_action
        )
        if agent.name == "explore" and (
            is_mcp
            or source in {"Write", "Edit", "NotebookEdit"}
            or (
                source == "Bash"
                and not shell_command_is_explore_safe(
                    str(arguments.get("command") or "")
                )
            )
            or source in {"Task", "Agent"}
        ):
            decision = DENY
        if not is_mcp and source == "Skill":
            skill = str(arguments.get("skill", "") or "")
            if agent.name == "explore" or skill not in engine._managed_skill_names:
                decision = DENY
        if not is_mcp and source in {"ExitPlanMode", "AskUserQuestion"}:
            decision = DENY
        if is_mcp:
            gated = await bridge.approval_gate(
                registry_source, arguments, decision, _action, title
            )
            if gated is not None:
                decision, _action, title = gated
                safe_action = redact_action(_action, engine._event_secrets())
                permission_action = permission_scope(_action, safe_action)
        if call_id not in engine._tool_events or call_id in engine._early_queued_calls:
            early_queued = call_id in engine._early_queued_calls
            await engine._flush_stream_redactors(parent=parent or "")
            safe_args = redact_arguments(
                engine._event_arguments(source, arguments), engine._event_secrets()
            )
            safe_title = redact_title(title, engine._event_secrets())
            state = {
                "tool": event_tool,
                "source_tool": wire,
                "registry_tool": registry_source,
                "policy_source": policy_source,
                "event_arguments": safe_args,
                "title": safe_title,
                "step": (
                    engine._step_states.setdefault(parent or "", StepState()).step
                    if early_queued
                    else await engine._start_new_step(parent)
                ),
                "parent_tool_use_id": parent,
                "agent_name": agent.name,
                "agent_id": str(hook_input.get("agent_id") or ""),
                "depth": depth,
                "permission_decision": decision,
                "permission_scope": permission_action,
                "permission_scope_is_opaque": is_permission_scope(permission_action),
                "started": False,
            }
            engine._tool_events[call_id] = state
            engine._tool_arguments[call_id] = dict(arguments)
            if early_queued:
                engine._early_queued_calls.discard(call_id)
            if not early_queued:
                await engine._publish(
                    {
                        "type": "tool_queued",
                        "step": state["step"],
                        "call_id": call_id,
                        "tool": event_tool,
                        "title": safe_title,
                        "arguments": json.dumps(safe_args, ensure_ascii=False),
                        "metadata": {
                            "source_tool": wire,
                            "registry_tool": registry_source,
                        },
                    },
                    parent_tool_use_id=parent,
                )
        if is_task_call and decision not in {DENY, ASK}:
            engine._pending_task_tool_ids.add(call_id)
        if decision == DENY:
            engine._pending_task_tool_ids.discard(call_id)
            engine._clear_native_snapshot(call_id)
            reason = (
                "Read-only explore agents cannot use this tool"
                if agent.name == "explore"
                else "Denied by OpenCuria permissions"
            )
            bridge.discard_mcp_call(call_id)
            await engine._finish_tool_error(call_id, reason, parent_id=parent)
            return bridge.hook_decision("deny", reason)
        if is_mcp and registry_source in bridge.tools:
            bridge.queue_mcp_call(
                registry_source, arguments, call_id, authorized=decision != ASK
            )
        if decision == ASK or (
            bridge.mode == "plan" and not is_mcp and source in NATIVE_TOOL_KEYS
        ):
            # Since CLI 2.1.299, a hook allow in Plan can fall through to its
            # auto-mode classifier instead of the host. Ask routes to our
            # paired callback; preserve the actual OpenCuria decision so an
            # allowed action does not become a new user approval prompt.
            return bridge.hook_decision("ask", "OpenCuria permission decision required")
        if not is_mcp and source in {"Write", "Edit"}:
            await engine._native_pre_tool(call_id, source, arguments=arguments)
        await engine._start_tool(call_id, parent_id=parent)
        return bridge.hook_decision("allow")

    async def post_tool_use(
        self, hook_input: dict[str, Any], tool_use_id: str | None, _context: Any
    ) -> dict[str, Any]:
        bridge, engine = self.bridge, self.engine
        call_id = str(tool_use_id or hook_input.get("tool_use_id") or "")
        state = engine._tool_events.get(call_id)
        if state is None:
            return {}
        engine._pending_task_tool_ids.discard(call_id)
        result = engine._tool_results.pop(call_id, None)
        output = ClaudeEventNormalizer.tool_output(
            result.output if result is not None else hook_input.get("tool_response")
        )
        bridge.discard_mcp_call(call_id)
        if result is not None and result.metadata.get("is_error"):
            await engine._finish_tool_error(
                call_id, output, parent_id=state.get("parent_tool_use_id")
            )
            return {}
        await engine._finish_tool_completed(
            call_id,
            output,
            parent_id=state.get("parent_tool_use_id"),
            attachments=(
                list(result.attachments or [])
                if result
                else ClaudeEventNormalizer.tool_attachments(
                    hook_input.get("tool_response")
                )
            ),
        )
        if state.get("tool") == "todowrite":
            await engine._send_todos(state.get("parent_tool_use_id"))
        return {}

    async def post_tool_failure(
        self, hook_input: dict[str, Any], tool_use_id: str | None, _context: Any
    ) -> dict[str, Any]:
        bridge, engine = self.bridge, self.engine
        call_id = str(tool_use_id or hook_input.get("tool_use_id") or "")
        state = engine._tool_events.get(call_id)
        if state is None:
            return {}
        engine._pending_task_tool_ids.discard(call_id)
        bridge.discard_mcp_call(call_id)
        error = redact_action(
            str(hook_input.get("error") or "Claude tool failed"),
            engine._event_secrets(),
        )
        await engine._finish_tool_error(
            call_id, error, parent_id=state.get("parent_tool_use_id")
        )
        return {}

    async def subagent_start(
        self, hook_input: dict[str, Any], tool_use_id: str | None, _context: Any
    ) -> dict[str, Any]:
        engine = self.engine
        agent_id = str(hook_input.get("agent_id") or "")
        if str(hook_input.get("agent_type") or "") == WORKFLOW_AGENT_TYPE:
            # Workflow agents have no Task call; never guess one for them.
            await engine._message_projector.start_workflow_agent(agent_id)
            return {}
        parent_tool = str(tool_use_id or engine._agent_parent_tool.get(agent_id) or "")
        if not parent_tool and len(engine._pending_task_tool_ids) == 1:
            candidate = next(iter(engine._pending_task_tool_ids))
            if candidate in engine._tool_events:
                parent_tool = candidate
            else:
                engine._pending_task_tool_ids.discard(candidate)
        elif not parent_tool and len(engine._pending_task_tool_ids) > 1:
            # Retire every ambiguous task callback without guessing which
            # child belongs to which parent tool invocation.
            for call_id in tuple(engine._pending_task_tool_ids):
                engine._pending_task_tool_ids.discard(call_id)
                state = engine._tool_events.get(call_id)
                if state is not None:
                    await engine._finish_tool_error(
                        call_id,
                        "Subagent task correlation is ambiguous",
                        parent_id=state.get("parent_tool_use_id"),
                    )
            return {}
        await engine._message_projector.start_subtask(
            agent_id,
            parent_tool,
            str(hook_input.get("description") or ""),
            agent_type=str(hook_input.get("agent_type") or ""),
        )
        return {}

    async def subagent_stop(
        self, hook_input: dict[str, Any], _tool_use_id: str | None, _context: Any
    ) -> dict[str, Any]:
        """Remember a stop request; the SDK task update supplies final status."""
        engine = self.engine
        agent_id = str(hook_input.get("agent_id") or "")
        if agent_id:
            engine._stopped_subagents.add(agent_id)
        return {}
