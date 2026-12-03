"""Project Claude SDK stream output into ordered harness steps and text."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

import structlog
from claude_agent_sdk import AssistantMessage, StreamEvent
from typing_extensions import override

from apps.harness.providers.base import Usage
from apps.harness.redaction import StreamingRedactor, redact_text

from .engine_base import ClaudeEngineBase
from .events import ClaudeEventNormalizer, StepState
from .runtime_state import (
    CLI_TOTAL_COST_KEY,
)

log = structlog.get_logger(__name__)


class ClaudeStreamProjection(ClaudeEngineBase):
    """Step, usage and stream-text events of :class:`ClaudeEngine`."""

    @override
    async def start_new_step(self, parent_tool_use_id: str | None = None) -> int:
        scope = parent_tool_use_id or ""
        state = self.step_states.setdefault(scope, StepState())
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
        await self.publish(
            {"type": "step_start", "step": state.step},
            parent_tool_use_id=parent_tool_use_id,
        )
        return state.step

    @override
    async def _finish_step(
        self,
        scope: str,
        usage: Usage | None = None,
        *,
        flush_redactors: bool = True,
    ) -> None:
        state = self.step_states.get(scope)
        if state is None or not state.started:
            return
        if flush_redactors:
            await self.flush_stream_redactors(parent=scope)
        if usage is None:
            usage = state.usage_by_message.get(state.current_message_id, Usage())
        finished_step = state.step
        finished_usage = usage
        # Commit locally before yielding to the observer: cancellation during an
        # emit must not make cleanup publish a second finish for this scope.
        state.started = False
        state.awaiting_next_step = False
        state.finished_usage = state.finished_usage.merge(finished_usage)
        await self.publish(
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
        state = self.step_states.setdefault(parent, StepState())
        if message_id and state.current_message_id != message_id:
            if state.current_message_id and state.started:
                await self._finish_step(parent)
            state.current_message_id = message_id
        if not state.started:
            await self.start_new_step(parent or None)
        return state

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
        await self.publish(
            {"type": "part_updated", "step": state.step, "delta": {field_name: text}},
            parent_tool_use_id=parent or None,
        )

    async def _flush_stream_redactor(self, key: str) -> None:
        """Flush one completed text/thinking block without losing event order."""
        redactor = self._stream_redactors.pop(key, None)
        if redactor is None:
            return
        parent, _session, _index, field_name = key
        state = self.step_states.setdefault(parent, StepState())
        if not state.started:
            await self.start_new_step(parent or None)
        await self._emit_stream_text(
            parent=parent,
            state=state,
            field_name=field_name,
            text=redactor.finish(),
        )
        self._pending_stream_text.pop(key, None)

    @override
    async def flush_stream_redactors(self, *, parent: str | None = None) -> None:
        """Flush content-block tails before tools, step finishes, or final output."""
        for key in list(self._stream_redactors):
            key_parent = key[0]
            if parent is None or key_parent == parent:
                await self._flush_stream_redactor(key)

    @override
    async def _emit_partial(self, message: StreamEvent) -> None:
        """Normalize stream boundaries and emit safe partial text/tool events."""
        raw = message.event
        if not raw:
            return
        parent = message.parent_tool_use_id or ""
        state = self.step_states.setdefault(parent, StepState())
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
                await self.flush_stream_redactors(parent=parent)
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
            await self.start_new_step(parent or None)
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
            key, StreamingRedactor(self.event_secrets())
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

    @override
    async def _emit_assistant(self, message: AssistantMessage) -> None:
        """Emit only content not already streamed for this API message."""
        parent, blocks = message.parent_tool_use_id or "", message.content
        state = self.step_states.setdefault(parent, StepState())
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
            await self.start_new_step(parent or None)
        state.current_message_id = message_id or state.current_message_id
        self._record_message_usage(state, message_id, message.usage)
        blocks_by_index = dict(enumerate(blocks))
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
                        text=redact_text(full_text, self.event_secrets()),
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
        for scope, state in list(self.step_states.items()):
            if scope and state.started:
                await self._finish_step(scope)
        root = self.step_states.get("")
        child_usage = Usage()
        for scope, state in self.step_states.items():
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
