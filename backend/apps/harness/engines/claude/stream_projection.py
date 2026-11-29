"""Project Claude SDK stream output into ordered harness step and tool events."""

from __future__ import annotations

import asyncio
import json
import math
from dataclasses import replace
from typing import Any

import structlog
from asgiref.sync import sync_to_async
from claude_agent_sdk import AssistantMessage, StreamEvent

from ...providers.base import Usage
from ...redaction import StreamingRedactor, redact_text
from ...todos.service import TodoService
from .events import ClaudeEventNormalizer, StepState, WorkflowRun
from .mcp_bridge import sanitize_mcp_attachments
from .policy import (
    NATIVE_TOOL_KEYS,
    workflow_label,
)
from .runtime_state import (
    CLI_TOTAL_COST_KEY,
)

# Upper bound for a tool hook waiting on the stream projection of its call.
TOOL_PROJECTION_TIMEOUT_S = 5.0
log = structlog.get_logger(__name__)


class ClaudeStreamProjection:
    """Step, tool, subtask and stream-text events of :class:`ClaudeEngine`."""

    async def _start_new_step(self, parent_tool_use_id: str | None = None) -> int:
        scope = parent_tool_use_id or ""
        state = self._step_states.setdefault(scope, StepState())
        if state.started:
            if state.active_calls or not state.awaiting_next_step:
                return state.step
            if state.current_message_id:
                return state.step
            await self._finish_step(scope)
        state.step += 1
        state.started = True
        state.awaiting_next_step = False
        if not parent_tool_use_id:
            self._steps = max(self._steps, state.step)
        await self._publish(
            {"type": "step_start", "step": state.step},
            parent_tool_use_id=parent_tool_use_id,
        )
        return state.step

    async def _finish_step(
        self,
        scope: str,
        usage: Usage | None = None,
        *,
        flush_redactors: bool = True,
    ) -> None:
        state = self._step_states.get(scope)
        if state is None or not state.started:
            return
        if flush_redactors:
            await self._flush_stream_redactors(parent=scope)
        if usage is None:
            usage = state.usage_by_message.get(state.current_message_id, Usage())
        finished_step = state.step
        finished_usage = usage
        # Commit locally before yielding to the observer: cancellation during an
        # emit must not make cleanup publish a second finish for this scope.
        state.started = False
        state.awaiting_next_step = False
        state.finished_usage = state.finished_usage.merge(finished_usage)
        await self._publish(
            {
                "type": "step_finish",
                "step": finished_step,
                "tokens": {
                    "prompt_tokens": finished_usage.prompt_tokens,
                    "completion_tokens": finished_usage.completion_tokens,
                    "total_tokens": finished_usage.total_tokens,
                },
                "cost": finished_usage.cost,
            },
            parent_tool_use_id=scope or None,
        )

    def _record_message_usage(
        self, state: StepState, message_id: str, raw: Any
    ) -> None:
        """Keep the latest complete snapshot for an API assistant message."""
        snapshot = (
            raw if isinstance(raw, Usage) else ClaudeEventNormalizer.message_usage(raw)
        )
        if snapshot is None or not message_id:
            return
        previous = state.usage_by_message.get(message_id, Usage())
        prompt_tokens = max(previous.prompt_tokens, snapshot.prompt_tokens)
        completion_tokens = max(previous.completion_tokens, snapshot.completion_tokens)
        state.usage_by_message[message_id] = Usage(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            cost=max(previous.cost, snapshot.cost),
        )

    async def _begin_message_turn(self, parent: str, message_id: str) -> StepState:
        """Give each API message its own step within its root/child scope."""
        state = self._step_states.setdefault(parent, StepState())
        if message_id and state.current_message_id != message_id:
            if state.current_message_id and state.started:
                await self._finish_step(parent)
            state.current_message_id = message_id
        if not state.started:
            await self._start_new_step(parent or None)
        return state

    async def _start_tool(self, call_id: str, *, parent_id: str | None) -> None:
        state = self._tool_events.get(call_id)
        if state is None or state.get("started"):
            return
        await self._flush_stream_redactors(parent=parent_id or "")
        state["started"] = True
        self._step_states.setdefault(parent_id or "", StepState()).active_calls.add(
            call_id
        )
        if state.get("source_tool") == "Workflow" and not parent_id:
            # Authorized and executing: its background agents may be admitted.
            self._workflow_runs[call_id] = WorkflowRun(
                label=redact_text(
                    workflow_label(self._tool_arguments.get(call_id, {})),
                    self._event_secrets(),
                )
            )
        await self._publish(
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

    async def _finish_tool_completed(
        self,
        call_id: str,
        output: str,
        *,
        parent_id: str | None,
        attachments: list[dict[str, Any]] | None = None,
    ) -> None:
        state = self._tool_events.pop(call_id, None)
        self._early_queued_calls.discard(call_id)
        self._tool_arguments.pop(call_id, None)
        tool_result = self._tool_results.pop(call_id, None)
        if state is None:
            self._native_file_snapshots.pop(call_id, None)
            return
        await self._flush_stream_redactors(parent=parent_id or "")
        output = redact_text(output, self._event_secrets())
        scope = str(parent_id or state.get("parent_tool_use_id") or "")
        step = self._step_states.setdefault(scope, StepState())
        step.active_calls.discard(call_id)
        if step.started and not step.active_calls:
            step.awaiting_next_step = True
        safe_attachments = sanitize_mcp_attachments(attachments)
        await self._publish(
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
                await self._publish(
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

    async def _finish_tool_error(
        self, call_id: str, error: str, *, parent_id: str | None
    ) -> None:
        state = self._tool_events.pop(call_id, None)
        self._early_queued_calls.discard(call_id)
        self._tool_arguments.pop(call_id, None)
        self._tool_results.pop(call_id, None)
        run = self._workflow_runs.get(call_id)
        if run is not None and not run.agents:
            # A failed Workflow call launched nothing to admit.
            self._workflow_runs.pop(call_id, None)
        if state is None:
            self._clear_native_snapshot(call_id)
            return
        self._clear_native_snapshot(call_id)
        await self._flush_stream_redactors(parent=parent_id or "")
        error = redact_text(error, self._event_secrets())
        scope = str(parent_id or state.get("parent_tool_use_id") or "")
        step = self._step_states.setdefault(scope, StepState())
        step.active_calls.discard(call_id)
        if step.started and not step.active_calls:
            step.awaiting_next_step = True
        await self._publish(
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
            await self._message_projector.finish_sdk_subtask(
                task_id, call_id, status, output
            )

    async def _send_todos(self, parent_tool_use_id: str | None = None) -> None:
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
        except Exception as exc:
            log.warning("claude_todos_snapshot_failed", error=type(exc).__name__)
            todos = []
        await self._publish(
            {"type": "todo_updated", "todos": todos},
            parent_tool_use_id=parent_tool_use_id,
        )

    def _stream_key(
        self, parent: str, session_id: str, index: int, slot: str
    ) -> tuple[str, str, int, str]:
        """Create a stable key for one stream content block."""
        return (parent, session_id, index, slot)

    async def _emit_stream_text(
        self, *, parent: str, state: StepState, field_name: str, text: str
    ) -> None:
        """Accumulate and emit only the already-redacted stream prefix."""
        if not text:
            return
        (state.text if field_name == "text" else state.reasoning).append(text)
        if parent:
            if field_name == "text":
                self._child_text[parent] = self._child_text.get(parent, "") + text
        elif field_name == "text":
            self._root_text.append(text)
        else:
            self._root_reasoning.append(text)
        await self._publish(
            {"type": "part_updated", "step": state.step, "delta": {field_name: text}},
            parent_tool_use_id=parent or None,
        )

    async def _flush_stream_redactor(self, key: str) -> None:
        """Flush one completed text/thinking block without losing event order."""
        redactor = self._stream_redactors.pop(key, None)
        if redactor is None:
            return
        parent, session, index, field_name = key
        state = self._step_states.setdefault(parent, StepState())
        if not state.started:
            await self._start_new_step(parent or None)
        await self._emit_stream_text(
            parent=parent,
            state=state,
            field_name=field_name,
            text=redactor.finish(),
        )
        self._pending_stream_text.pop(key, None)

    async def _flush_stream_redactors(self, *, parent: str | None = None) -> None:
        """Flush content-block tails before tools, step finishes, or final output."""
        for key in list(self._stream_redactors):
            key_parent = key[0]
            if parent is None or key_parent == parent:
                await self._flush_stream_redactor(key)

    def _mark_tool_projected(self, call_id: str) -> None:
        """Record that the projector has reached a call's ``tool_use`` block."""
        if call_id:
            self._projected_tool_calls.setdefault(call_id, asyncio.Event()).set()

    async def _await_tool_projection(self, call_id: str, parent: str | None) -> None:
        """Hold a tool hook until the stream projection has reached its call.

        The SDK runs hook callbacks as soon as they arrive, while stream
        messages wait in a buffer for the projector. Tool events published
        early would close the reasoning or text part still being streamed and
        split it mid-sentence. Scopes without partial stream events never
        wait; a stalled projection delays the hook only boundedly.
        """
        state = self._step_states.get(parent or "")
        if not call_id or state is None or not state.streams_partials:
            return
        projected = self._projected_tool_calls.setdefault(call_id, asyncio.Event())
        if projected.is_set():
            return
        try:
            await asyncio.wait_for(projected.wait(), TOOL_PROJECTION_TIMEOUT_S)
        except asyncio.TimeoutError:
            log.warning("claude_tool_projection_timeout")

    async def _queue_stream_tool(
        self, *, parent: str, call_id: str, source_name: str
    ) -> None:
        """Project a known tool at its observed stream position, before policy."""
        if not call_id or call_id in self._early_queued_calls:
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

        await self._flush_stream_redactors(parent=parent)
        state = self._step_states.setdefault(parent, StepState())
        if not state.started:
            step = await self._start_new_step(parent or None)
        else:
            state.awaiting_next_step = False
            step = state.step
        self._early_queued_calls.add(call_id)
        await self._publish(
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

    async def _emit_partial(self, message: StreamEvent) -> None:
        """Normalize stream boundaries and emit safe partial text/tool events."""
        raw = message.event
        if not raw:
            return
        parent = message.parent_tool_use_id or ""
        state = self._step_states.setdefault(parent, StepState())
        state.streams_partials = True
        event_type = str(raw.get("type") or "")

        if event_type == "message_start":
            api_message = raw.get("message")
            api_message_id = (
                str(api_message.get("id") or "")
                if isinstance(api_message, dict)
                else ""
            )
            if api_message_id and api_message_id != state.current_message_id:
                await self._flush_stream_redactors(parent=parent)
                state = await self._begin_message_turn(parent, api_message_id)
            snapshot = ClaudeEventNormalizer.stream_usage(message)
            if snapshot is not None:
                self._record_message_usage(state, *snapshot)
            return

        snapshot = ClaudeEventNormalizer.stream_usage(message)
        if snapshot is not None:
            message_id, message_usage = snapshot
            if not message_id:
                message_id = state.current_message_id
            if message_id:
                self._record_message_usage(
                    state,
                    message_id,
                    {
                        "input_tokens": message_usage.prompt_tokens,
                        "output_tokens": message_usage.completion_tokens,
                    },
                )

        if event_type == "content_block_start":
            block = ClaudeEventNormalizer.stream_block_start(message)
            if block is None:
                return
            index, kind, tool_name, call_id = block
            message_id = state.current_message_id
            if message_id:
                state.block_types[(message_id, index)] = kind
                order = state.block_order.setdefault(message_id, [])
                if (index, kind) not in order:
                    order.append((index, kind))
            if kind == "tool_use":
                await self._queue_stream_tool(
                    parent=parent, call_id=call_id, source_name=tool_name
                )
                # Only now: a released hook must see the early queue entry.
                self._mark_tool_projected(call_id)
            return

        if event_type == "content_block_stop":
            index = ClaudeEventNormalizer.stream_block_stop(message)
            if index is None:
                return
            message_id = state.current_message_id
            kind = state.block_types.get((message_id, index), "")
            if kind in {"text", "thinking"}:
                field_name = "text" if kind == "text" else "reasoning"
                key = self._stream_key(parent, message_id, index, field_name)
                await self._flush_stream_redactor(key)
            slot = "text" if kind == "text" else "thinking"
            if (
                message_id
                and kind in {"text", "thinking"}
                and (message_id, index, slot) in state.streamed
            ):
                state.completed_blocks.add((message_id, index, kind))
            return

        parsed = ClaudeEventNormalizer.partial_delta(message)
        if parsed is None:
            return
        index, slot, field_name, text = parsed
        if not text:
            return
        message_id = state.current_message_id
        if not message_id:
            return
        if not state.started:
            await self._start_new_step(parent or None)
        if slot == "text":
            state.current_message_id = message_id
        block_kind = "text" if slot == "text" else "thinking"
        state.block_types.setdefault((message_id, index), block_kind)
        order = state.block_order.setdefault(message_id, [])
        if (index, block_kind) not in order:
            order.append((index, block_kind))
        streamed_key = (message_id, index, slot)
        state.streamed[streamed_key] = state.streamed.get(streamed_key, "") + text
        key = self._stream_key(parent, message_id, index, field_name)
        redactor = self._stream_redactors.setdefault(
            key, StreamingRedactor(self._event_secrets())
        )
        previous_pending = redactor.pending_text
        previous_combined = self._pending_stream_text.get(key, "")
        visible_prefix = (
            previous_combined[: -len(previous_pending)]
            if previous_pending and previous_combined.endswith(previous_pending)
            else previous_combined
        )
        emitted = redactor.push(text)
        self._pending_stream_text[key] = (
            visible_prefix + emitted + redactor.pending_text
        )
        await self._emit_stream_text(
            parent=parent, state=state, field_name=field_name, text=emitted
        )

    async def _emit_assistant(self, message: AssistantMessage) -> None:
        """Emit only content not already streamed for this API message."""
        parent, blocks = message.parent_tool_use_id or "", message.content
        state = self._step_states.setdefault(parent, StepState())
        message_id = message.message_id or message.uuid or ""
        tool_call_ids = [
            str(getattr(block, "id", "") or "")
            for block in blocks
            if ClaudeEventNormalizer.block_type(block) == "tool_use"
        ]
        if message_id and message_id in state.completed_messages:
            for call_id in tool_call_ids:
                self._mark_tool_projected(call_id)
            return
        if message_id:
            state = await self._begin_message_turn(parent, message_id)
        elif not state.started:
            await self._start_new_step(parent or None)
        state.current_message_id = message_id or state.current_message_id
        self._record_message_usage(state, message_id, message.usage)
        blocks_by_index = {index: block for index, block in enumerate(blocks)}
        ordered_blocks = state.block_order.get(message_id, [])
        if ordered_blocks:
            seen_indices = {index for index, _kind in ordered_blocks}
            ordered_blocks = [
                *ordered_blocks,
                *[
                    (index, ClaudeEventNormalizer.block_type(block))
                    for index, block in enumerate(blocks)
                    if index not in seen_indices
                ],
            ]
        else:
            ordered_blocks = [
                (index, ClaudeEventNormalizer.block_type(block))
                for index, block in enumerate(blocks)
            ]

        for index, kind in ordered_blocks:
            block = blocks_by_index.get(index)
            if block is None:
                continue
            kind = ClaudeEventNormalizer.block_type(block)
            if kind not in {"text", "thinking"}:
                if kind == "tool_use" and message_id:
                    state.completed_blocks.add((message_id, index, kind))
                continue
            if message_id and (message_id, index, kind) in state.completed_blocks:
                continue
            slot = "text" if kind == "text" else "thinking"
            field_name = "text" if kind == "text" else "reasoning"
            full_text = ClaudeEventNormalizer.content_text(block)
            if not full_text:
                continue
            key = self._stream_key(parent, message_id, index, field_name)
            streamed_key = (message_id, index, slot)
            accumulated = state.streamed.get(streamed_key, "")
            redactor = self._stream_redactors.get(key)
            if redactor is not None and full_text.startswith(accumulated):
                suffix = full_text[len(accumulated) :]
                prior_pending = redactor.pending_text
                prior_combined = self._pending_stream_text.get(key, "")
                visible_prefix = (
                    prior_combined[: -len(prior_pending)]
                    if prior_pending and prior_combined.endswith(prior_pending)
                    else prior_combined
                )
                combined = redactor.push(suffix, final=True)
                full_safe = (
                    combined[len(visible_prefix) :]
                    if combined.startswith(visible_prefix)
                    else combined
                )
                self._stream_redactors.pop(key, None)
                self._pending_stream_text.pop(key, None)
                if full_safe:
                    await self._emit_stream_text(
                        parent=parent,
                        state=state,
                        field_name=field_name,
                        text=full_safe,
                    )
            else:
                if redactor is not None:
                    await self._flush_stream_redactor(key)
                if not accumulated or not full_text.startswith(accumulated):
                    await self._emit_stream_text(
                        parent=parent,
                        state=state,
                        field_name=field_name,
                        text=redact_text(full_text, self._event_secrets()),
                    )
            state.streamed[streamed_key] = full_text
            if message_id:
                state.completed_blocks.add((message_id, index, kind))

        if message_id:
            state.completed_messages.add(message_id)
            if len(state.completed_messages) > 2048:
                state.completed_messages.pop()
        for call_id in tool_call_ids:
            self._mark_tool_projected(call_id)

    @staticmethod
    def _stored_cost_baseline(engine_state: dict[str, Any] | None) -> float:
        """Read the persisted cumulative CLI cost; ignore malformed values."""
        value = (engine_state or {}).get(CLI_TOTAL_COST_KEY)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        return float(value) if math.isfinite(value) and value > 0 else 0.0

    def _per_run_usage(self, usage: Usage) -> Usage:
        """Reduce the CLI's cumulative cost to what this run spent.

        ``total_cost_usd`` includes every turn the CLI restored on ``--resume``.
        If the restored state was lost, the total restarts below the stored
        baseline and already is this run's cost.
        """
        total = usage.cost if math.isfinite(usage.cost) else 0.0
        baseline = self._cost_baseline
        run_cost = total - baseline if total >= baseline else total
        return replace(usage, cost=max(0.0, run_cost))

    async def _finalize_abandoned_tools(self, reason: str) -> None:
        """Close tool events that cannot receive a completion after run failure."""
        for call_id, state in list(self._tool_events.items()):
            self._tool_results.pop(call_id, None)
            self._tool_arguments.pop(call_id, None)
            if self._bridge is not None:
                self._bridge.discard_mcp_call(call_id)
            await self._finish_tool_error(
                call_id,
                reason,
                parent_id=state.get("parent_tool_use_id"),
            )
            self._pending_task_tool_ids.discard(call_id)
            if state.get("source_tool") in {"Task", "Agent"}:
                task_id = self._subtask_by_tool.get(call_id, "")
                if task_id:
                    await self._message_projector.finish_sdk_subtask(
                        task_id, call_id, "error", reason
                    )
                else:
                    await self._finish_subtask_from_tool(call_id, reason, "error")
        for call_id in list(self._workflow_runs):
            await self._message_projector.close_workflow(call_id, "error", reason)

    def _reconcile_closed_root_usage(
        self, root: StepState | None, usage: Usage
    ) -> None:
        """Track result-only overhead without reopening a completed UI step."""
        if root is not None:
            # Result usage is authoritative at session completion. Do not emit
            # another step_finish for a step whose lifecycle is already closed.
            root.finished_usage = root.finished_usage.merge(usage)

    async def _flush_open_steps(self, usage: Usage) -> None:
        """Finish open scopes and reconcile cumulative result usage once."""
        for scope, state in list(self._step_states.items()):
            if scope and state.started:
                await self._finish_step(scope)
        root = self._step_states.get("")
        child_usage = Usage()
        for scope, state in self._step_states.items():
            if scope:
                child_usage = child_usage.merge(state.finished_usage)
        local_usage = (
            root.usage_by_message.get(root.current_message_id, Usage())
            if root is not None and root.started
            else Usage()
        )
        prior = (
            (root.finished_usage if root is not None else Usage())
            .merge(child_usage)
            .merge(local_usage)
        )
        residual = Usage(
            prompt_tokens=max(0, usage.prompt_tokens - prior.prompt_tokens),
            completion_tokens=max(0, usage.completion_tokens - prior.completion_tokens),
            total_tokens=max(0, usage.total_tokens - prior.total_tokens),
            cost=max(0.0, usage.cost - prior.cost),
        )
        if root is not None and root.started:
            final_usage = local_usage.merge(residual)
            await self._finish_step("", final_usage)
        else:
            self._reconcile_closed_root_usage(root, residual)
