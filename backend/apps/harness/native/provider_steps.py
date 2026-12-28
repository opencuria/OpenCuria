"""One native provider step: streaming, retries and context compaction."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import NotRequired, Protocol, TypedDict, Unpack

import structlog

from apps.harness.compaction import (
    CONTEXT_OVERFLOW_COMPACTION_ERROR,
    apply_compaction,
    apply_overflow_replay,
    build_compaction_prompt,
    ensure_current_user,
    find_previous_summary,
    select,
)
from apps.harness.contracts import engine as engine_contracts
from apps.harness.contracts.handover import HANDOVER_FINISH, PauseGate, RunPausing
from apps.harness.media.context import limit_image_messages
from apps.harness.prompts.max_steps import MAX_STEPS_PROMPT
from apps.harness.provider_accounts.resolver import ResolvedModel
from apps.harness.providers.base import (
    ChatOptions,
    Delta,
    LLMMessage,
    ToolSchema,
    Usage,
)
from apps.harness.providers.context_errors import is_context_overflow_error
from apps.harness.providers.retry import (
    RETRY_MAX_RETRIES,
    is_retryable_provider_error,
    retry_delay,
)
from apps.harness.tools.invocation import AuthorizedToolDispatcher

from .tool_calls import ToolCallAssembler, ToolSlot, parse_arguments
from .turn import NativeTurn, StepOutcome, StepRequest

log = structlog.get_logger(__name__)


class ModelResolver(Protocol):
    """Resolve a model ref to an adapter plus bare provider model id."""

    def __call__(self, model_ref: str) -> ResolvedModel:
        """Return provider adapter and limits for *model_ref*."""
        ...


@dataclass(frozen=True)
class ModelBinding:
    """How a runner reaches its models: resolver and per-request chat options."""

    resolve: ModelResolver
    chat_options: ChatOptions | None = None


class ProviderCall(TypedDict):
    """One step to ask a provider for."""

    #: Model reference (required).
    model: str
    #: The conversation as the model sees it (required).
    messages: list[LLMMessage]
    #: Tools the model may call (required).
    schemas: list[ToolSchema]
    #: Number of the step in its turn (required).
    step: int
    #: Settings of the request; absent: the runner's own.
    chat_options: NotRequired[ChatOptions]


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


def _aside(pause: PauseGate) -> PauseGate:
    """Return a gate for work the turn can do without; only that work leaves by it.

    It hears what is asked of *pause*, whose runs stay where they are.
    """
    gate = PauseGate()
    gate.begin()

    def follow() -> None:
        gate.request(pause.pressing(lambda: False))

    pause.watch(follow)
    follow()
    return gate


class NativeProviderSteps(AuthorizedToolDispatcher):
    """Provider calls of :class:`~apps.harness.native.runner.HarnessRunner`.

    Streams one model step into text, reasoning and tool calls, retries
    transient failures, and compacts history on overflow or length stops.
    """

    chat_options: ChatOptions
    _resolve_model: ModelResolver

    def _compaction_runner(self) -> CompactionRunner:
        """Return a fresh runner without event sink for the compaction agent."""
        raise NotImplementedError

    def _step_request(
        self, messages: list[LLMMessage], schemas: list[ToolSchema], *, is_last: bool
    ) -> StepRequest:
        """Build provider inputs for a normal or last-step turn."""
        if not is_last:
            return StepRequest(messages, schemas, self.chat_options)
        return StepRequest(
            [*messages, LLMMessage(role="assistant", content=MAX_STEPS_PROMPT)],
            [],
            replace(self.chat_options, tool_choice="none"),
        )

    async def _send_request(
        self, turn: NativeTurn, request: StepRequest, step: int
    ) -> StepOutcome:
        return await self._provider_step_with_transient_retry(
            turn.opts.pause,
            model=turn.model,
            messages=request.messages,
            schemas=request.schemas,
            step=step,
            chat_options=request.chat_options,
        )

    async def _provider_step_with_overflow_retry(
        self, turn: NativeTurn, step: int, *, is_last_step: bool = False
    ) -> StepOutcome:
        """Run one provider step, compacting and retrying once on overflow errors.

        A compaction replaces ``turn.messages``.
        """
        request = self._step_request(turn.messages, turn.schemas, is_last=is_last_step)
        try:
            outcome = await self._send_request(turn, request, step)
        except Exception as exc:
            if not is_context_overflow_error(exc):
                raise
        else:
            return outcome
        turn.messages = await self._maybe_compact_history(turn, overflow=True)
        retry = self._step_request(turn.messages, turn.schemas, is_last=is_last_step)
        try:
            return await self._send_request(turn, retry, step)
        except Exception as retry_exc:
            if is_context_overflow_error(retry_exc):
                raise RuntimeError(CONTEXT_OVERFLOW_COMPACTION_ERROR) from retry_exc
            raise

    async def _length_retry_once(
        self, turn: NativeTurn, step: int, *, is_last_step: bool = False
    ) -> StepOutcome | None:
        """Retry one length-stopped step after compaction (bounded to 1).

        Returns the retried outcome and replaces ``turn.messages`` with the
        compacted history, or None when compaction had nothing to summarize
        and the original length stop stands.
        """
        compacted = await self._maybe_compact_history(turn)
        if compacted is turn.messages:
            return None
        turn.messages = compacted
        request = self._step_request(compacted, turn.schemas, is_last=is_last_step)
        return await self._send_request(turn, request, step)

    async def _provider_step_with_transient_retry(
        self, pause: PauseGate | None = None, **call: Unpack[ProviderCall]
    ) -> StepOutcome:
        """Run one provider step, retrying timeouts, transport drops, and 5xx.

        Between two attempts the turn may leave this worker through *pause*.
        """
        attempt = 0
        while True:
            try:
                return await self._provider_step(**call)
            except Exception as exc:
                if not is_retryable_provider_error(exc) or attempt >= RETRY_MAX_RETRIES:
                    raise
                attempt += 1
                await self._wait_for_retry(
                    exc, call["step"], attempt, pause or PauseGate()
                )

    async def _wait_for_retry(
        self, exc: Exception, step: int, attempt: int, pause: PauseGate
    ) -> None:
        """Announce and wait out the backoff before retry *attempt*.

        A provider may ask for hours. Nothing of the step is under way meanwhile,
        so the next worker of a turn that leaves simply asks for it again.
        """
        delay = retry_delay(attempt, error=exc)
        log.warning(
            "provider_step_retry",
            attempt=attempt,
            delay_seconds=delay,
            error_type=type(exc).__name__,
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
        await pause.rest(asyncio.sleep(delay))
        await pause.clearance()
        await self._send({"type": "retry_attempt", "step": step, "attempt": attempt})

    async def _provider_step(
        self,
        *,
        model: str,
        messages: list[LLMMessage],
        schemas: list[ToolSchema],
        step: int,
        chat_options: ChatOptions | None = None,
    ) -> StepOutcome:
        """Stream one provider step and accumulate text/tool calls/usage.

        Fragments group into calls as :mod:`~apps.harness.native.tool_calls`
        describes. Ordered ``tool_queued`` contract: on the *first fragment*
        for each slot a ``tool_queued`` ``{type, step, call_id, tool, title,
        arguments}`` event is sent immediately at the observed provider
        position, never delayed to step end, so the timeline creates the
        pending tool row before any later text delta. A single provider
        :class:`Delta` may carry text/reasoning/tool together; deltas are
        processed in stream order and fragments within one delta in wire
        order, the only representable provider order.
        """
        resolved = self._resolve_model(model)
        assembler = ToolCallAssembler(step)
        text_parts: list[str] = []
        usage = Usage()
        finish_reason = ""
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
            await self._stream_delta(delta, step, assembler)
        return StepOutcome("".join(text_parts), assembler.calls(), usage, finish_reason)

    async def _stream_delta(
        self, delta: Delta, step: int, assembler: ToolCallAssembler
    ) -> None:
        """Forward a delta's text and reasoning and queue its new tool calls."""
        for kind, value in (("text", delta.text), ("reasoning", delta.reasoning)):
            if value:
                await self._send(
                    {"type": "part_updated", "step": step, "delta": {kind: value}}
                )
        for fragment in delta.tool_calls or ():
            slot = assembler.add(fragment)
            if slot is not None:
                await self._queue_tool(slot, step)

    async def _queue_tool(self, slot: ToolSlot, step: int) -> None:
        """Announce a tool call at its provider position."""
        await self._send(
            {
                "type": "tool_queued",
                "step": step,
                "call_id": slot.queued_id,
                "tool": slot.name,
                "title": self._tool_title(slot.name, parse_arguments(slot.arguments)),
                "arguments": slot.arguments,
            }
        )

    async def _maybe_compact_history(
        self, turn: NativeTurn, *, overflow: bool = False, ended: bool = False
    ) -> list[LLMMessage]:
        """Summarize the turn's history via the hidden compaction agent.

        Returns the compacted messages, or ``turn.messages`` itself when there
        is nothing to summarize or compaction failed. A turn that has *ended*
        never moves: it goes without a summary when its worker is to end, and the
        next turn begins with one.

        Raises:
            RunPausing: When the turn left its worker meanwhile.
        """
        messages = turn.messages
        if turn.agent.name == "compaction":
            return messages
        limits = turn.limits
        selection = select(messages, limits)
        if not selection.head:
            return messages
        prompt = build_compaction_prompt(
            selection.head, previous_summary=find_previous_summary(messages)
        )
        if not prompt.strip():
            return messages
        try:
            result = await self._compaction_runner().run(
                prompt,
                "compaction",
                turn.model,
                turn.mode,
                engine_contracts.RunOptions(
                    auto_approve=True,
                    history=[],
                    auto_compact=False,
                    session_id=turn.opts.session_id,
                    workspace_id=turn.opts.workspace_id,
                    organization_id=turn.opts.organization_id,
                    pause=_aside(turn.opts.pause) if ended else turn.opts.pause,
                ),
            )
        except Exception:
            # Compaction is best effort: the turn continues on full history.
            log.warning("compaction_failed", exc_info=True, secret_safe=True)
            return messages
        if result.finish_reason == HANDOVER_FINISH and not ended:
            # The next worker summarizes before it goes on.
            turn.compaction_due = True
            raise RunPausing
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
        # What the last step filled is summarized; the next worker leaves it so.
        turn.totals.last_step = Usage()
        return compacted
