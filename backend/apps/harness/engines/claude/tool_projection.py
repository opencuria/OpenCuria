"""Project Claude tool calls into balanced harness tool lifecycle events."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import structlog
from asgiref.sync import sync_to_async
from typing_extensions import override

from apps.harness.redaction import redact_text
from apps.harness.todos.service import TodoService

from .engine_base import ClaudeEngineBase
from .events import QueuedCall, StepState, WorkflowRun
from .mcp_bridge import sanitize_mcp_attachments
from .policy import NATIVE_TOOL_KEYS, workflow_label

log = structlog.get_logger(__name__)

#: Upper bound for a tool hook waiting on the stream projection of its call.
TOOL_PROJECTION_TIMEOUT_S = 5.0


class ClaudeToolProjection(ClaudeEngineBase):
    """Tool, subtask and todo events of :class:`ClaudeEngine`."""

    @override
    async def start_tool(self, call_id: str, *, parent_id: str | None) -> None:
        state = self.tool_events.get(call_id)
        if state is None or state.get("started"):
            return
        await self.flush_stream_redactors(parent=parent_id or "")
        state["started"] = True
        self.step_states.setdefault(parent_id or "", StepState()).active_calls.add(
            call_id
        )
        if state.get("source_tool") == "Workflow" and not parent_id:
            # Authorized and executing: its background agents may be admitted.
            self._workflow_runs[call_id] = WorkflowRun(
                label=redact_text(
                    workflow_label(self.tool_arguments.get(call_id, {})),
                    self.event_secrets(),
                )
            )
        await self.publish(
            {
                "type": "tool_started",
                "step": state["step"],
                "call_id": call_id,
                "tool": state["tool"],
                "title": state["title"],
                "arguments": json.dumps(state["event_arguments"], ensure_ascii=False),
            },
            parent_tool_use_id=parent_id,
        )

    def _settle_step(
        self, call_id: str, state: dict[str, Any], parent_id: str | None
    ) -> None:
        """Drop a finished call from its step; the last one ends the step."""
        scope = str(parent_id or state.get("parent_tool_use_id") or "")
        step = self.step_states.setdefault(scope, StepState())
        step.active_calls.discard(call_id)
        if step.started and not step.active_calls:
            step.awaiting_next_step = True

    @override
    async def finish_tool_completed(
        self,
        call_id: str,
        output: str,
        *,
        parent_id: str | None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> None:
        state = self.tool_events.pop(call_id, None)
        self.early_queued_calls.pop(call_id, None)
        self.tool_arguments.pop(call_id, None)
        tool_result = self.tool_results.pop(call_id, None)
        if state is None:
            self._native_file_snapshots.pop(call_id, None)
            return
        await self.flush_stream_redactors(parent=parent_id or "")
        output = redact_text(output, self.event_secrets())
        self._settle_step(call_id, state, parent_id)
        safe_attachments = sanitize_mcp_attachments(attachments)
        await self.publish(
            {
                "type": "tool_completed",
                "step": state["step"],
                "call_id": call_id,
                "tool": state["tool"],
                "output": output[:100000],
                "attachments": safe_attachments,
            },
            parent_tool_use_id=parent_id,
        )
        if state.get("source_tool") in {"Write", "Edit"}:
            await self._native_post_tool(call_id, state)
        if state.get("tool") in {"write", "edit"}:
            metadata = state.get("tool_result_metadata")
            if not isinstance(metadata, dict) and tool_result is not None:
                metadata = tool_result.metadata
            patch = metadata.get("unified_diff") if isinstance(metadata, dict) else None
            path = metadata.get("path") if isinstance(metadata, dict) else None
            if isinstance(patch, str) and patch and isinstance(path, str):
                await self.publish(
                    {
                        "type": "patch",
                        "step": state.get("step"),
                        "call_id": call_id,
                        "tool": state.get("tool", ""),
                        "title": f"Patch {path}",
                        "path": path,
                        "unified_diff": patch[: 128 * 1024],
                    },
                    parent_tool_use_id=state.get("parent_tool_use_id"),
                )

    @override
    async def finish_tool_error(
        self, call_id: str, error: str, *, parent_id: str | None
    ) -> None:
        state = self.tool_events.pop(call_id, None)
        self.early_queued_calls.pop(call_id, None)
        self.tool_arguments.pop(call_id, None)
        self.tool_results.pop(call_id, None)
        run = self._workflow_runs.get(call_id)
        if run is not None and not run.agents:
            # A failed Workflow call launched nothing to admit.
            self._workflow_runs.pop(call_id, None)
        if state is None:
            self.clear_native_snapshot(call_id)
            return
        self.clear_native_snapshot(call_id)
        await self.flush_stream_redactors(parent=parent_id or "")
        error = redact_text(error, self.event_secrets())
        self._settle_step(call_id, state, parent_id)
        await self.publish(
            {
                "type": "tool_error",
                "step": state["step"],
                "call_id": call_id,
                "tool": state["tool"],
                "error": str(error)[:4000],
            },
            parent_tool_use_id=parent_id,
        )

    async def _finish_subtask_from_tool(
        self, call_id: str, output: str, status: str
    ) -> None:
        task_id = self._subtask_by_tool.get(call_id, "")
        if task_id:
            await self.finish_sdk_subtask(task_id, call_id, status, output)

    @override
    async def send_todos(self, parent_tool_use_id: str | None = None) -> None:
        try:
            sid = self._options.session_id if self._options else ""
            todos_service = TodoService()
            stored = await sync_to_async(todos_service.list)(sid)
            todos = [
                {
                    "content": x.content,
                    "status": x.status,
                    "priority": x.priority,
                    "order": x.order,
                }
                for x in stored.items
            ]
        except Exception:
            # The todo snapshot is informational; a failed read sends none.
            log.warning("claude_todos_snapshot_failed", exc_info=True, secret_safe=True)
            todos = []
        await self.publish(
            {"type": "todo_updated", "todos": todos},
            parent_tool_use_id=parent_tool_use_id,
        )

    @override
    def _mark_tool_projected(self, call_id: str) -> None:
        """Record that the projector has reached a call's ``tool_use`` block."""
        if call_id:
            self._projected_tool_calls.setdefault(call_id, asyncio.Event()).set()

    @override
    async def await_tool_projection(self, call_id: str, parent: str | None) -> None:
        """Hold a tool hook until the stream projection has reached its call.

        The SDK runs hook callbacks as soon as they arrive, while stream
        messages wait in a buffer for the projector. Tool events published
        early would close the reasoning or text part still being streamed and
        split it mid-sentence. Scopes without partial stream events never
        wait; a stalled projection delays the hook only boundedly.
        """
        state = self.step_states.get(parent or "")
        if not call_id or state is None or not state.streams_partials:
            return
        projected = self._projected_tool_calls.setdefault(call_id, asyncio.Event())
        if projected.is_set():
            return
        try:
            await asyncio.wait_for(projected.wait(), TOOL_PROJECTION_TIMEOUT_S)
        except TimeoutError:
            log.warning("claude_tool_projection_timeout")

    @override
    async def _queue_stream_tool(
        self, *, parent: str, call_id: str, source_name: str
    ) -> None:
        """Project a known tool at its observed stream position, before policy."""
        if not call_id or call_id in self.early_queued_calls:
            return
        registry_name = ""
        if source_name in NATIVE_TOOL_KEYS:
            key = NATIVE_TOOL_KEYS[source_name]
            try:
                registry_name = self.tools.get(key).name
            except KeyError:
                return
        else:
            # MCP calls queue once the permission hook supplies exact input;
            # native CLI tools are observable here before arguments arrive.
            return

        await self.flush_stream_redactors(parent=parent)
        state = self.step_states.setdefault(parent, StepState())
        if not state.started:
            step = await self.start_new_step(parent or None)
        else:
            state.awaiting_next_step = False
            step = state.step
        self.early_queued_calls[call_id] = QueuedCall(registry_name, step, parent)
        await self.publish(
            {
                "type": "tool_queued",
                "step": step,
                "call_id": call_id,
                "tool": registry_name,
                "title": source_name,
                "arguments": "",
                "metadata": {
                    "source_tool": source_name,
                    "registry_tool": registry_name,
                },
            },
            parent_tool_use_id=parent or None,
        )

    @override
    async def _finalize_abandoned_tools(self, reason: str) -> None:
        """Close tool events that cannot receive a completion after run failure."""
        for call_id, state in list(self.tool_events.items()):
            self.tool_results.pop(call_id, None)
            self.tool_arguments.pop(call_id, None)
            if self._bridge is not None:
                self._bridge.discard_mcp_call(call_id)
            await self.finish_tool_error(
                call_id,
                reason,
                parent_id=state.get("parent_tool_use_id"),
            )
            self.pending_task_tool_ids.discard(call_id)
            if state.get("source_tool") in {"Task", "Agent"}:
                task_id = self._subtask_by_tool.get(call_id, "")
                if task_id:
                    await self.finish_sdk_subtask(task_id, call_id, "error", reason)
                else:
                    await self._finish_subtask_from_tool(call_id, reason, "error")
        for call_id in list(self._workflow_runs):
            await self.close_workflow(call_id, "error", reason)
