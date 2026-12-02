"""One native provider step: streaming, retries and context compaction."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any, Protocol

import structlog

from apps.harness.agents.definitions import AgentDefinition
from apps.harness.compaction import (
    CONTEXT_OVERFLOW_COMPACTION_ERROR,
    ModelLimits,
    apply_compaction,
    apply_overflow_replay,
    build_compaction_prompt,
    ensure_current_user,
    find_previous_summary,
    select,
)
from apps.harness.contracts import engine as engine_contracts
from apps.harness.media.context import limit_image_messages
from apps.harness.prompts.max_steps import MAX_STEPS_PROMPT
from apps.harness.providers.base import ChatOptions, LLMMessage, ToolSchema, Usage
from apps.harness.providers.context_errors import is_context_overflow_error
from apps.harness.providers.retry import (
    RETRY_MAX_RETRIES,
    is_retryable_provider_error,
    retry_delay,
)
from apps.harness.tools.invocation import _PendingToolCall

log = structlog.get_logger(__name__)


class CompactionRunner(Protocol):
    """A fresh native runner that runs the hidden compaction agent."""

    async def run(
        self,
        prompt: str,
        agent_name: str,
        model: str,
        mode: str = "build",
        opts: engine_contracts.RunOptions | None = None,
    ) -> engine_contracts.RunResult:
        """Run one agent turn and return the aggregated result."""
        ...


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """Parse raw tool arguments (JSON string or dict) into a dict."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


class NativeProviderSteps:
    """Provider calls of :class:`~apps.harness.native.runner.HarnessRunner`.

    Streams one model step into text, reasoning and tool calls, retries
    transient failures, and compacts history on overflow or length stops.
    """

    def _compaction_runner(self) -> CompactionRunner:
        """Return a fresh runner without event sink for the compaction agent."""
        raise NotImplementedError

    def _last_step_request(
        self,
        messages: list[LLMMessage],
        schemas: list[ToolSchema],
        is_last: bool,
    ) -> tuple[list[LLMMessage], list[ToolSchema], ChatOptions]:
        """Build provider inputs for a normal or last-step turn."""
        if not is_last:
            return messages, schemas, self.chat_options
        return (
            [*messages, LLMMessage(role="assistant", content=MAX_STEPS_PROMPT)],
            [],
            replace(self.chat_options, tool_choice="none"),
        )

    async def _provider_step_with_overflow_retry(
        self,
        *,
        model: str,
        messages: list[LLMMessage],
        schemas: list[ToolSchema],
        step: int,
        agent: AgentDefinition,
        mode: str,
        opts: engine_contracts.RunOptions,
        is_last_step: bool = False,
    ) -> tuple[str, list[_PendingToolCall], Usage, list[LLMMessage], str]:
        """Run one provider step, compacting and retrying once on overflow errors."""
        request_messages, request_schemas, request_opts = self._last_step_request(
            messages, schemas, is_last_step
        )
        try:
            text, calls, usage, finish = await self._provider_step_with_transient_retry(
                model=model,
                messages=request_messages,
                schemas=request_schemas,
                step=step,
                chat_options=request_opts,
            )
            return text, calls, usage, messages, finish
        except Exception as exc:
            if not is_context_overflow_error(exc):
                raise
            compacted = await self._maybe_compact_history(
                messages=messages,
                agent=agent,
                model=model,
                mode=mode,
                opts=opts,
                limits=ModelLimits(
                    context_length=opts.context_length,
                    max_output_tokens=opts.max_output_tokens,
                ),
                overflow=True,
            )
            retry_messages, retry_schemas, retry_opts = self._last_step_request(
                compacted, schemas, is_last_step
            )
            try:
                (
                    text,
                    calls,
                    usage,
                    finish,
                ) = await self._provider_step_with_transient_retry(
                    model=model,
                    messages=retry_messages,
                    schemas=retry_schemas,
                    step=step,
                    chat_options=retry_opts,
                )
            except Exception as retry_exc:
                if is_context_overflow_error(retry_exc):
                    raise RuntimeError(CONTEXT_OVERFLOW_COMPACTION_ERROR) from retry_exc
                raise
            return text, calls, usage, compacted, finish

    async def _length_retry_once(
        self,
        *,
        model: str,
        messages: list[LLMMessage],
        schemas: list[ToolSchema],
        step: int,
        agent: AgentDefinition,
        mode: str,
        opts: engine_contracts.RunOptions,
        text: str,
        calls: list[_PendingToolCall],
        usage: Usage,
        is_last_step: bool = False,
    ) -> tuple[str, list[_PendingToolCall], Usage | None, list[LLMMessage], str]:
        """Retry one length-stopped step after compaction (bounded to 1).

        Returns the retried ``(text, calls, usage, messages, finish)``;
        ``usage`` is None when compaction had nothing to summarize and the
        original length stop stands.
        """
        compacted = await self._maybe_compact_history(
            messages=messages,
            agent=agent,
            model=model,
            mode=mode,
            opts=opts,
            limits=ModelLimits(
                context_length=opts.context_length,
                max_output_tokens=opts.max_output_tokens,
            ),
        )
        if compacted is messages:
            return text, calls, None, messages, "length"
        request_messages, request_schemas, request_opts = self._last_step_request(
            compacted, schemas, is_last_step
        )
        retried = await self._provider_step_with_transient_retry(
            model=model,
            messages=request_messages,
            schemas=request_schemas,
            step=step,
            chat_options=request_opts,
        )
        retried_text, retried_calls, retried_usage, retried_finish = retried
        return retried_text, retried_calls, retried_usage, compacted, retried_finish

    async def _provider_step_with_transient_retry(
        self,
        *,
        model: str,
        messages: list[LLMMessage],
        schemas: list[ToolSchema],
        step: int,
        chat_options: ChatOptions | None = None,
    ) -> tuple[str, list[_PendingToolCall], Usage, str]:
        """Run one provider step, retrying timeouts, transport drops, and 5xx."""
        attempt = 0
        while True:
            try:
                return await self._provider_step(
                    model=model,
                    messages=messages,
                    schemas=schemas,
                    step=step,
                    chat_options=chat_options,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not is_retryable_provider_error(exc) or attempt >= RETRY_MAX_RETRIES:
                    raise
                attempt += 1
                delay = retry_delay(attempt, error=exc)
                log.warning(
                    "provider_step_retry",
                    attempt=attempt,
                    delay_seconds=delay,
                    error=str(exc),
                )
                await self._send(
                    {
                        "type": "retry_scheduled",
                        "step": step,
                        "attempt": attempt,
                        "delay_seconds": delay,
                        "error": str(exc),
                    }
                )
                await asyncio.sleep(delay)
                await self._send(
                    {"type": "retry_attempt", "step": step, "attempt": attempt}
                )

    async def _provider_step(
        self,
        *,
        model: str,
        messages: list[LLMMessage],
        schemas: list[ToolSchema],
        step: int,
        chat_options: ChatOptions | None = None,
    ) -> tuple[str, list[_PendingToolCall], Usage, str]:
        """Stream one provider step and accumulate text/tool calls/usage.

        Tool fragments are grouped by stream key (OpenCode ``finishAll``
        equivalent: every slot with a name is finalized at step end).
        A usable ``index`` (neither missing, ``None`` nor ``""``) is the
        stream key verbatim — numeric Chat/Bedrock indexes stay numeric,
        Responses ``item_id`` strings stay strings (never cast to int).
        Fragments without a usable index are grouped by their call ``id``
        so arguments of two different call IDs are never concatenated
        into one string.

        Ordered ``tool_queued`` contract: on
        the *first fragment* for each slot a ``tool_queued``
        ``{type, step, call_id, tool, title, arguments}`` event is sent
        immediately at the observed provider position — never delayed to
        step end — so the timeline creates the pending tool row before
        any later text delta. A single provider :class:`Delta` may carry
        text/reasoning/tool together; deltas are processed in stream
        order and fragments within one delta in wire order, which is the
        only representable provider order (the :class:`Delta` shape does
        not encode intra-delta text-vs-tool precedence).

        ``call_id`` stability: the queued id is the real provider id
        when the first fragment carries one, otherwise a unique
        provisional ``call-{step}-{n}`` (or ``call-{step}-{index}`` for
        indexed slots without an id). When the real id arrives in a
        later fragment for the same slot the slot is rebound to it; the
        queued provisional id is carried as ``queued_id`` so persistence
        can rebind that exact row, and the final call uses the real id.

        Final call order preserves provider positions: numeric stream
        keys (explicit ordered blocks) sort numerically; all other keys
        (Responses ``item_id``, synthetic ``call-{step}-{n}`` and
        ``{index}#{n}`` split keys) keep first-seen observed order
        instead of lexicographic string sorting.
        """
        fragments: dict[Any, dict[str, Any]] = {}
        id_to_key: dict[str, Any] = {}
        split_to_key: dict[tuple[str, str], Any] = {}
        slot_order: dict[Any, int] = {}
        order_counter = 0
        next_slot = 0
        current_key: Any = None
        text_parts: list[str] = []
        usage = Usage()
        finish_reason = ""
        resolved = self._resolve_model(model)

        def _provisional_call_id(key: Any, slot_id: str) -> str:
            """Return the stable queued id for a newly opened slot."""
            if slot_id:
                return slot_id
            if isinstance(key, str):
                return key
            return f"call-{step}-{key}"

        async def _emit_queued(key: Any) -> None:
            slot = fragments[key]
            queued_id = _provisional_call_id(key, str(slot.get("id", "") or ""))
            slot["queued_id"] = queued_id
            name = str(slot.get("name", "") or "")
            raw = str(slot.get("arguments", "") or "")
            try:
                title = self._tool_title(name, _parse_arguments(raw))
            except Exception:  # pragma: no cover -- title never breaks loop
                title = name
            await self._send(
                {
                    "type": "tool_queued",
                    "step": step,
                    "call_id": queued_id,
                    "tool": name,
                    "title": title,
                    "arguments": raw,
                }
            )

        async for delta in resolved.adapter.chat_stream(
            resolved.model_id,
            limit_image_messages(messages),
            schemas,
            chat_options or self.chat_options,
        ):
            if delta.usage is not None:
                usage = usage.merge(delta.usage)
            if delta.finish_reason:
                finish_reason = str(delta.finish_reason)
            if delta.text:
                text_parts.append(delta.text)
                await self._send(
                    {
                        "type": "part_updated",
                        "step": step,
                        "delta": {"text": delta.text},
                    }
                )
            if delta.reasoning:
                await self._send(
                    {
                        "type": "part_updated",
                        "step": step,
                        "delta": {"reasoning": delta.reasoning},
                    }
                )
            for fragment in delta.tool_calls or ():
                if not isinstance(fragment, dict):
                    continue
                # Usable stream key: an explicit ``index`` (numeric Chat /
                # Bedrock index or Responses ``item_id`` string) used
                # verbatim — never cast to int. Missing key, ``None`` and
                # ``""`` all mean "no stream key" (Bedrock emits no index).
                # ``0``/``False`` are usable keys (never treated as
                # missing): bools stay verbatim keys like any other index.
                raw_index = fragment.get("index")
                has_usable_index = raw_index is not None and (
                    not isinstance(raw_index, str) or raw_index != ""
                )
                fragment_id = fragment.get("id") or ""
                fragment_name = fragment.get("name") or ""
                if not has_usable_index:
                    if fragment_id:
                        # Group by call id: same id continues its slot, a
                        # new id opens a new slot — never concatenate
                        # arguments of two different call IDs.
                        existing = id_to_key.get(fragment_id)
                        if existing is not None and existing in fragments:
                            key = existing
                        else:
                            key = f"call-{step}-{next_slot}"
                            next_slot += 1
                            id_to_key[fragment_id] = key
                    elif (
                        fragment_name
                        and current_key is not None
                        and current_key in fragments
                        and str(fragments[current_key].get("id", "") or "")
                    ):
                        # After a fully-identified slot, an id-less fragment
                        # cannot be a continuation — open a fresh slot.
                        key = f"call-{step}-{next_slot}"
                        next_slot += 1
                    elif (
                        fragment_name
                        and current_key is not None
                        and current_key in fragments
                        and str(fragments[current_key].get("name", "") or "")
                        and str(fragments[current_key].get("name", "") or "")
                        != fragment_name
                    ):
                        # Id-less fragment starting a *different* tool name:
                        # new slot instead of gluing two tools into slot 0.
                        # (Same-name/args-only fragments continue the slot
                        # so fragmented arguments stay concatenated.)
                        key = f"call-{step}-{next_slot}"
                        next_slot += 1
                    elif current_key is not None and current_key in fragments:
                        # Fragmented-arguments continuation of the active
                        # id-less slot.
                        key = current_key
                    else:
                        key = f"call-{step}-{next_slot}"
                        next_slot += 1
                else:
                    key = raw_index
                    if fragment_id:
                        known = id_to_key.get(fragment_id)
                        if known is not None and known in fragments and known != key:
                            # Same call id already accumulating under a
                            # different key: keep one slot per call id.
                            key = known
                        else:
                            # Same stream index reused for a new call id
                            # (provider restarted the slot): never concat
                            # arguments of two different call IDs — split
                            # into a side slot.
                            slot_for_key = fragments.get(key)
                            slot_id = (
                                str(slot_for_key.get("id", "") or "")
                                if slot_for_key
                                else ""
                            )
                            if (
                                slot_for_key is not None
                                and slot_id
                                and slot_id != fragment_id
                            ):
                                split_pair = (str(raw_index), fragment_id)
                                split_key = split_to_key.get(split_pair)
                                if split_key is None or split_key not in fragments:
                                    split_key = f"{raw_index}#{next_slot}"
                                    next_slot += 1
                                    split_to_key[split_pair] = split_key
                                    id_to_key[fragment_id] = split_key
                                key = split_key
                            else:
                                id_to_key[fragment_id] = key
                if key not in fragments:
                    fragments[key] = {"id": "", "name": "", "arguments": ""}
                    slot_order[key] = order_counter
                    order_counter += 1
                slot = fragments[key]
                if fragment_id and not slot.get("id"):
                    slot["id"] = fragment_id
                if fragment_name and not slot.get("name"):
                    slot["name"] = fragment_name
                args = fragment.get("arguments", "")
                if isinstance(args, dict):
                    args = json.dumps(args)
                if args:
                    slot["arguments"] += str(args)
                # tool_queued on *first fragment* for each slot: the slot
                # just opened (or already existed but has never been
                # queued, e.g. created before its name arrived). Uses the
                # provisional id when no real id is known yet; the service
                # rebinds when the real id arrives later. A
                # nameless slot cannot emit yet (no tool known).
                if slot.get("name") and not slot.get("queued_id"):
                    await _emit_queued(key)
                current_key = key
        calls: list[_PendingToolCall] = []
        # Preserve provider positions: numeric stream keys (explicit
        # ordered blocks) sort numerically; every other key keeps
        # first-seen observed order (never lexicographic string order,
        # so "item-10" stays after "item-2" when observed that way).
        numeric_keys = sorted(
            (
                key
                for key in fragments
                if isinstance(key, int) and not isinstance(key, bool)
            ),
        )
        numeric_set = set(numeric_keys)
        observed_keys = [
            key
            for key, _ in sorted(slot_order.items(), key=lambda item: item[1])
            if key not in numeric_set
        ]
        for key in [*numeric_keys, *observed_keys]:
            slot = fragments[key]
            name = str(slot.get("name", "") or "")
            if not name:
                continue
            raw = str(slot.get("arguments", "") or "")
            slot_id = str(slot.get("id", "") or "")
            if slot_id:
                call_id = slot_id
            else:
                call_id = str(slot.get("queued_id", "") or "")
                if not call_id:
                    call_id = _provisional_call_id(key, "")
            calls.append(
                _PendingToolCall(
                    call_id=call_id,
                    name=name,
                    arguments=_parse_arguments(raw),
                    raw_arguments=raw,
                    queued_id=str(slot.get("queued_id", "") or ""),
                )
            )
        return "".join(text_parts), calls, usage, finish_reason

    async def _maybe_compact_history(
        self,
        *,
        messages: list[LLMMessage],
        agent: AgentDefinition,
        model: str,
        mode: str,
        opts: engine_contracts.RunOptions,
        limits: ModelLimits,
        overflow: bool = False,
    ) -> list[LLMMessage]:
        """Summarize history via the hidden compaction agent."""
        if agent.name == "compaction":
            return messages
        selection = select(messages, limits)
        if not selection.head:
            return messages
        previous_summary = find_previous_summary(messages)
        prompt = build_compaction_prompt(
            selection.head,
            previous_summary=previous_summary,
        )
        if not prompt.strip():
            return messages
        try:
            child = self._compaction_runner()
            result = await child.run(
                prompt,
                "compaction",
                model,
                mode,
                engine_contracts.RunOptions(
                    auto_approve=True,
                    history=[],
                    auto_compact=False,
                    session_id=opts.session_id,
                    workspace_id=opts.workspace_id,
                    organization_id=opts.organization_id,
                ),
            )
            summary = (result.output or "").strip()
            if not summary:
                return messages
            compacted, tail_start_id = apply_compaction(messages, summary, limits)
            if overflow:
                compacted = apply_overflow_replay(messages, compacted)
            else:
                compacted = ensure_current_user(messages, compacted)
            await self._send(
                {
                    "type": "compaction",
                    "summary": summary[:32_768],
                    "auto": True,
                    "overflow": overflow,
                    "tail_start_id": tail_start_id,
                }
            )
            return compacted
        except Exception as exc:  # pragma: no cover -- compaction must not abort
            log.warning("compaction_failed", error=str(exc))
            return messages
