"""Project Claude SDK messages and task lifecycle into harness events."""

from __future__ import annotations

import asyncio
from typing import Any

import structlog
from claude_agent_sdk import (
    TERMINAL_TASK_STATUSES,
    AssistantMessage,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TaskNotificationMessage,
    TaskProgressMessage,
    TaskStartedMessage,
    UserMessage,
)
from claude_agent_sdk.types import Message
from typing_extensions import override

from apps.harness.agents.definitions import canonical_subagent_type
from apps.harness.contracts.engine import RunOptions
from apps.harness.engines.catalog import (
    CLAUDE_AGENT_SDK_VERSION,
    CLAUDE_CODE_CLI_VERSION,
)
from apps.harness.providers.base import Usage
from apps.harness.redaction import redact_text

from .engine_base import ClaudeEngineBase
from .events import ClaudeEventNormalizer, StepState
from .runtime_state import CLI_TOTAL_COST_KEY

log = structlog.get_logger(__name__)

#: Claude Code's tool result when it cannot ask the host for permission (its
#: control channel is closed); it reads like the user's refusal.
CONTROL_CHANNEL_REFUSAL = (
    "The user doesn't want to take this action right now. STOP what you are "
    "doing and wait for the user to tell you how to proceed."
)
#: What the chat shows instead: the call never reached OpenCuria.
UNHOOKED_REFUSAL_ERROR = (
    "System error: Claude Code refused this call without asking OpenCuria "
    "(its control channel was closed). No one declined it."
)


class ClaudeMessageProjection(ClaudeEngineBase):
    """SDK message and task lifecycle projection of :class:`ClaudeEngine`.

    The engine's other parts own event sinks, tool execution, stream
    projection and session state; this part only routes SDK lifecycle events.
    """

    async def handle_message(
        self, message: Message
    ) -> tuple[ResultMessage, str, Usage] | None:
        """Dispatch SDK messages to stream, task, and session projections.

        Returns the terminal result, its output text and usage once the run's
        result message arrives.
        """
        if isinstance(message, ResultMessage):
            return await self._handle_result(message)
        if isinstance(message, StreamEvent):
            await self._emit_partial(message)
        elif isinstance(message, AssistantMessage):
            await self._emit_assistant(message)
        elif isinstance(message, UserMessage):
            await self.handle_user_tool_results(message)
        elif isinstance(message, SystemMessage):
            await self._handle_system(message)
        return None

    async def _handle_result(
        self, message: ResultMessage
    ) -> tuple[ResultMessage, str, Usage]:
        """Bind the final transcript id; raise a failed run's redacted error."""
        if message.session_id:
            await self.bind_external_session(str(message.session_id))
        usage = ClaudeEventNormalizer.result_usage(message)
        if message.is_error and message.subtype != "error_max_turns":
            errors = list(message.errors or [])
            detail = "; ".join(map(str, errors)) or str(
                message.result or message.subtype or "Claude run failed"
            )
            raise RuntimeError(self._safe_error_text(detail))
        return message, str(message.result or ""), usage

    async def _handle_system(self, message: SystemMessage) -> None:
        """Route task lifecycle and session frames."""
        self._track_task_gate(message)
        if isinstance(message, TaskStartedMessage):
            await self._handle_task_started(message)
        elif isinstance(message, TaskProgressMessage):
            await self.handle_task_progress(message)
        elif isinstance(message, TaskNotificationMessage):
            await self.handle_task_notification(message)
        else:
            if message.subtype in {"init", "session_start", "session_started"}:
                session_id = str(message.data.get("session_id") or "")
                if session_id:
                    await self.bind_external_session(session_id)
            await self.handle_task_updated(message)

    def _track_task_gate(self, message: SystemMessage) -> None:
        """Tell the task gate about tasks of every type and the CLI's state."""
        data = message.data or {}
        task = str(data.get("task_id") or "")
        if message.subtype == "task_started":
            self._task_gate.task_started(task)
        elif message.subtype == "task_notification":
            self._task_gate.task_settled(task)
        elif message.subtype == "task_updated":
            patch = data.get("patch")
            status = patch.get("status") if isinstance(patch, dict) else None
            if status in TERMINAL_TASK_STATUSES:
                self._task_gate.task_settled(task)
        elif message.subtype == "session_state_changed":
            self._task_gate.session_state(str(data.get("state") or ""))

    async def _handle_task_started(self, message: TaskStartedMessage) -> None:
        """Remember a Workflow run's task id, else admit the task as a subtask."""
        run = self._workflow_runs.get(str(message.tool_use_id or ""))
        if run is not None:
            # Remember the run's task id; later task updates may omit
            # the Workflow call id.
            run.task_id = str(message.task_id or "")
            return
        await self.start_subtask(
            str(message.task_id or ""),
            str(message.tool_use_id or ""),
            str(message.description or ""),
            task_type=str(message.task_type or message.data.get("task_type") or ""),
        )

    def _subtask_tool(self, task: str, tool: str = "") -> str:
        """Resolve only admitted task identities, including late terminal updates."""
        parent = self.agent_parent_tool.get(task) or next(
            (
                call
                for call, task_id in self._subtask_by_tool.items()
                if task_id == task
            ),
            "",
        )
        return parent if task and (not tool or tool == parent) else ""

    @override
    async def start_subtask(
        self,
        task: str,
        tool: str,
        description: str,
        *,
        task_type: str = "",
        agent_type: str | None = None,
    ) -> None:
        """Admit native agent delegations, never generic CLI background tasks.

        Task lifecycle frames also describe shells and monitors. Classify before
        consuming a pending Agent/Task call, and share admission with SDK hooks.
        """
        if not task or task in self.finished_subtasks:
            return
        try:
            canonical_task_type = canonical_subagent_type(task_type)
        except ValueError:
            canonical_task_type = ""
        if task_type and not canonical_task_type and task_type != "local_agent":
            return
        tool = self._delegating_call(
            task, tool, untyped=not task_type and agent_type is None
        )
        if not tool:
            return
        parent = self.tool_events.get(tool, {})
        canonical_type = self._subagent_type(
            task, parent, canonical_task_type or None, agent_type
        )
        if canonical_type is None:
            return
        self.pending_task_tool_ids.discard(tool)
        self._subtask_by_tool[tool] = task
        self.agent_parent_tool[task] = tool
        self._agent_kind[task] = canonical_type
        self.agent_type_raw[task] = canonical_type
        if task in self.started_subtasks:
            # A hook or the projector announces it at this moment.
            await self.await_subagent(task)
        else:
            await self._announce_subtask(task, tool, parent, description)

    def _delegating_call(self, task: str, tool: str, *, untyped: bool) -> str:
        """Return the Agent/Task call that delegated *task* ("" if none)."""
        known_tool = self._subtask_tool(task)
        if not tool:
            tool = known_tool
            # A completely untyped frame cannot identify a pending delegation.
            if not tool and untyped:
                return ""
            if not tool and len(self.pending_task_tool_ids) == 1:
                tool = next(iter(self.pending_task_tool_ids))
        if not tool or (known_tool and known_tool != tool):
            return ""
        # The permission key "task" also covers TaskStop/TaskUpdate/etc.; only
        # the original native invocation proves an actual agent delegation.
        source_tool = self.tool_events.get(tool, {}).get("source_tool")
        if not known_tool and source_tool not in {"Agent", "Task"}:
            return ""
        return tool

    def _subagent_type(
        self,
        task: str,
        parent: dict[str, Any],
        task_type: str | None,
        agent_type: str | None,
    ) -> str | None:
        """Return the canonical subagent type of a delegation, None if unknown."""
        if agent_type is not None:
            raw_type: object = agent_type
        elif task in self.agent_type_raw:
            raw_type = self.agent_type_raw[task]
        else:
            arguments = parent.get("event_arguments", {})
            requested_type = (
                arguments.get("subagent_type") if isinstance(arguments, dict) else ""
            )
            raw_type = task_type or requested_type or ""
        try:
            return canonical_subagent_type(str(raw_type))
        except ValueError:
            if agent_type is not None:
                self.agent_type_raw[task] = agent_type
            return None

    async def _announce_subtask(
        self, task: str, tool: str, parent: dict[str, Any], description: str
    ) -> None:
        """Open the subtask's scope under its parent step and announce it."""
        canonical_type = self._agent_kind[task]
        self.agent_depth[task] = int(parent.get("depth", 0)) + 1
        state = self.step_states.setdefault(tool, StepState())
        if parent:
            state.step = int(parent["step"])
            state.started = True
            state.active_calls.add(tool)
        await self._admit_subagent(
            task,
            {
                "type": "subtask_started",
                "subtask_id": task,
                "child_session_id": "",
                "agent": canonical_type,
                "description": redact_text(
                    description or canonical_type, self.event_secrets()
                )[:500],
                "model": self._model,
                "parent_tool_use_id": tool,
            },
        )

    async def _admit_subagent(self, agent_id: str, event: dict[str, Any]) -> None:
        """Publish a subagent's start; what it does waits until that is done."""
        self.started_subtasks.add(agent_id)
        self._projected_tool_calls.setdefault(agent_id, asyncio.Event())
        await self._send(event)
        self._mark_tool_projected(agent_id)

    async def handle_user_tool_results(self, message: UserMessage) -> None:
        """Finalize tool calls from SDK tool-result messages if hooks lagged."""
        tool_results = ClaudeEventNormalizer.user_tool_results(message)
        for call_id, value, is_error in tool_results:
            state = self.tool_events.get(call_id)
            if state is None:
                if is_error and (
                    ClaudeEventNormalizer.tool_output(value).strip()
                    == CONTROL_CHANNEL_REFUSAL
                ):
                    await self._project_unhooked_refusal(call_id)
                continue
            result = self.tool_results.pop(call_id, None)
            output = ClaudeEventNormalizer.tool_output(
                result.output if result is not None else value
            )
            if is_error or (result is not None and result.metadata.get("is_error")):
                await self.finish_tool_error(
                    call_id,
                    output or "OpenCuria tool execution failed",
                    parent_id=state.get("parent_tool_use_id"),
                )
                continue
            await self.finish_tool_completed(
                call_id,
                output,
                parent_id=state.get("parent_tool_use_id"),
                attachments=(
                    list(result.attachments or [])
                    if result
                    else ClaudeEventNormalizer.tool_attachments(value)
                ),
            )
            if state.get("tool") == "todowrite":
                await self.send_todos(state)

    async def _project_unhooked_refusal(self, call_id: str) -> None:
        """Show a refusal the CLI sent without asking OpenCuria as a system error.

        Claude Code answers a permission request it cannot send (its control
        channel is closed) with a text that reads like the user's refusal. A
        call that never reached the PreToolUse hook was never put to the user,
        so its refusal is a system failure, never a user decision.
        """
        queued = self.early_queued_calls.pop(call_id, None)
        if queued is None:
            return
        log.error(
            "claude_tool_refused_without_control_channel",
            call_id=call_id,
            tool=queued.tool,
            secret_safe=True,
        )
        await self.publish(
            {
                "type": "tool_error",
                "step": queued.step,
                "call_id": call_id,
                "tool": queued.tool,
                "error": UNHOOKED_REFUSAL_ERROR,
            },
            parent_tool_use_id=queued.parent or None,
        )

    async def handle_task_progress(self, message: TaskProgressMessage) -> None:
        """Project SDK task progress while its parent task remains active."""
        task = str(message.task_id or "")
        workflow = self._workflow_call(task, str(message.tool_use_id or ""))
        if workflow:
            await self.handle_workflow_progress(
                workflow, message.data.get("workflow_progress")
            )
            return
        parent_tool = self._subtask_tool(task, str(message.tool_use_id or ""))
        if not parent_tool or task in self.finished_subtasks:
            return
        await self._send(
            {
                "type": "subtask_updated",
                "subtask_id": task,
                "agent": self._agent_kind.get(task, "general"),
                "description": redact_text(
                    str(message.description or ""), self.event_secrets()
                )[:500],
                "last_tool_name": redact_text(
                    str(message.last_tool_name or ""), self.event_secrets()
                )[:100],
                "usage": dict(message.usage or {}),
                "parent_tool_use_id": parent_tool,
            }
        )

    async def handle_task_notification(self, message: TaskNotificationMessage) -> None:
        """Map task notifications to one terminal subtask status."""
        task = str(message.task_id or "")
        status = self._terminal_status(str(message.status or ""))
        workflow = self._workflow_call(task, str(message.tool_use_id or ""))
        if workflow:
            await self.close_workflow(workflow, status, str(message.summary or ""))
            return
        tool = self._subtask_tool(task, str(message.tool_use_id or ""))
        if not tool or task in self.finished_subtasks:
            return
        await self.finish_sdk_subtask(task, tool, status, str(message.summary or ""))

    async def handle_task_updated(self, message: SystemMessage) -> None:
        """Project authoritative task updates and mirrored-session failures."""
        if message.subtype == "mirror_error":
            log.error(
                "claude_session_mirror_failed",
                error=self._safe_error_text(
                    (message.data or {}).get("error", "session mirror failed"),
                ),
            )
            raise RuntimeError("Claude session transcript mirror failed")
        if message.subtype != "task_updated":
            return
        data = message.data
        raw_patch = data.get("patch")
        patch: dict[str, Any] = raw_patch if isinstance(raw_patch, dict) else {}
        status = str(patch.get("status") or "")
        if status not in {"completed", "failed", "killed", "stopped"}:
            return
        task = str(data.get("task_id") or "")
        status = self._terminal_status(str(patch.get("status") or ""))
        workflow = self._workflow_call(task, str(data.get("tool_use_id") or ""))
        if workflow:
            await self.close_workflow(
                workflow,
                status,
                ClaudeEventNormalizer.tool_output(
                    patch.get("result") or patch.get("error")
                ),
            )
            return
        tool = self._subtask_tool(task, str(data.get("tool_use_id") or ""))
        if not tool:
            return
        if task in self.finished_subtasks:
            previous = self._subtask_terminal_status.get(task, "")
            if status == "aborted" and previous != "aborted":
                await self.revise_subtask_terminal_status(task, tool, status)
            return
        await self.finish_sdk_subtask(
            task,
            tool,
            status,
            ClaudeEventNormalizer.tool_output(
                patch.get("result") or patch.get("error")
            ),
        )

    @staticmethod
    def _terminal_status(value: str) -> str:
        """Map an SDK terminal task status to a subtask status."""
        if value == "completed":
            return "completed"
        if value in {"killed", "stopped"}:
            return "aborted"
        return "error"

    def _workflow_call(self, task: str, tool: str) -> str:
        """Return the authorized Workflow call a task frame belongs to."""
        runs = self._workflow_runs
        if tool in runs:
            return tool
        if not task:
            return ""
        return next((call for call, run in runs.items() if run.task_id == task), "")

    @override
    async def start_workflow_agent(self, agent_id: str) -> None:
        """Admit a dynamic-workflow agent under the latest authorized Workflow.

        SubagentStart names no workflow, so an agent is admitted only while a
        root Workflow call OpenCuria authorized is running; otherwise it stays
        unmapped and its tool calls fail closed. It runs with the general
        subagent's scope and is keyed by its own agent id, because one
        Workflow call fans out to many agents with separate transcripts.
        """
        if (
            not agent_id
            or agent_id in self.started_subtasks
            or agent_id in self.finished_subtasks
            or not self._workflow_runs
        ):
            return
        run = self._workflow_runs[next(reversed(self._workflow_runs))]
        run.agents.append(agent_id)
        options = self._options or RunOptions()
        self.agent_parent_tool[agent_id] = agent_id
        self._agent_kind[agent_id] = "general"
        self.agent_type_raw[agent_id] = "general"
        self.agent_depth[agent_id] = options.depth + 1
        await self._admit_subagent(
            agent_id,
            {
                "type": "subtask_started",
                "subtask_id": agent_id,
                "child_session_id": "",
                "agent": "general",
                "description": f"{run.label or 'Workflow'} · agent {len(run.agents)}",
                "model": self._model,
                "parent_tool_use_id": agent_id,
            },
        )

    async def handle_workflow_progress(self, workflow: str, entries: object) -> None:
        """Finish workflow agents the run reports as done or failed."""
        run = self._workflow_runs.get(workflow)
        if run is None or not isinstance(entries, list):
            return
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "workflow_agent":
                continue
            agent_id = str(entry.get("agentId") or "")
            state = str(entry.get("state") or "")
            if agent_id not in run.agents or state not in {"done", "error"}:
                continue
            await self.finish_sdk_subtask(
                agent_id,
                agent_id,
                "completed" if state == "done" else "error",
                str(entry.get("resultPreview") or entry.get("error") or ""),
            )

    @override
    async def close_workflow(self, workflow: str, status: str, summary: str) -> None:
        """End a Workflow run and settle agents that reported no outcome."""
        run = self._workflow_runs.pop(workflow, None)
        if run is None:
            return
        for agent_id in run.agents:
            await self.finish_sdk_subtask(agent_id, agent_id, status, summary)

    @override
    async def finish_sdk_subtask(
        self, task: str, tool: str, status: str, summary: str
    ) -> None:
        """Emit exactly one terminal subtask event and release its parent step."""
        if not self._subtask_tool(task, tool) or task in self.finished_subtasks:
            return
        self.finished_subtasks.add(task)
        self._subtask_terminal_status[task] = status
        summary = redact_text(
            summary or self._child_text.get(tool, ""), self.event_secrets()
        )
        self._subtask_terminal_summary[task] = summary[:500]
        await self._send(
            {
                "type": "subtask_finished",
                "subtask_id": task,
                "child_session_id": "",
                "agent": self._agent_kind.get(task, "general"),
                "status": status,
                "summary": summary[:500],
                "parent_tool_use_id": tool,
            }
        )
        if tool:
            self._subtask_by_tool.pop(tool, None)
        self.stopped_subagents.discard(task)
        # Retain identity until run reset to correlate late authoritative aborts.
        self.agent_parent_tool[task] = tool
        self.agent_depth.pop(task, None)
        self.agent_type_raw.pop(task, None)
        state = self.step_states.get(tool)
        if state is not None:
            state.active_calls.discard(tool)
            state.awaiting_next_step = not bool(state.active_calls)
        self._child_text.pop(tool, None)

    async def revise_subtask_terminal_status(
        self, task: str, tool: str, status: str
    ) -> None:
        """Preserve a later authoritative abort after an optimistic completion."""
        if status != "aborted" or not self._subtask_tool(task, tool):
            return
        event = {
            "type": "subtask_finished",
            "subtask_id": task,
            "child_session_id": "",
            "agent": self._agent_kind.get(task, "general"),
            "status": status,
            "summary": self._subtask_terminal_summary.get(task, ""),
            "parent_tool_use_id": tool,
        }
        await self._send(event)
        self._subtask_terminal_status[task] = status

    async def bind_external_session(self, external_id: str) -> None:
        """Bind each validated external transcript ID to this harness run."""
        if not self.on_binding:
            return
        try:
            external_id = self._runtime_state.valid_external_session_id(external_id)
        except ValueError:
            return
        if external_id in self._bound_session_ids:
            return
        self._bound_session_ids.add(external_id)
        state: dict[str, Any] = {
            "harness_id": "claude",
            "cli_version": CLAUDE_CODE_CLI_VERSION,
            "sdk_version": CLAUDE_AGENT_SDK_VERSION,
            "model": self._model,
            "mode": self._mode,
        }
        # Binding replaces the stored engine state; carry the cost baseline over:
        # what the conversation had cost when the turn began, in any worker.
        baseline = self._cost_baseline - self._usage_before.cost
        if baseline > 0:
            state[CLI_TOTAL_COST_KEY] = baseline
        await self.on_binding(external_id, state)
