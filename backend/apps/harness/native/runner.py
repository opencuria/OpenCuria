"""Agentic loop for the native harness engine.

:func:`HarnessRunner.run` drives one agent turn: it composes the system
prompt, calls the provider with permission-filtered tool schemas,
streams deltas via an ``emit`` callback, gates ``ask`` tools through an
``on_permission`` callback, executes approved tools, and repeats until
a text-only answer, an optional last step, an abort, or a doom-loop
guard.

Permission ``ask`` and question tools wait until the user resolves them
or the run is aborted. An optional timeout still auto-denies (permissions)
or raises ``ToolError`` (questions) when tests set one. Cancellation
(``asyncio.CancelledError``) is re-raised after emitting an ``aborted``
event so callers still observe cancellation.

Independent tool calls in one step run concurrently. Results are fed
back to the model in the original emitted call order. A single tool
failure does not cancel its siblings.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field, replace
from typing import Any

import structlog

from apps.harness.access.base import (
    HARNESS_WORKSPACE_ROOT,
    MissingAccessor,
    WorkspaceAccessor,
)
from apps.harness.agents.definitions import (
    SMALL_MODEL,
    get_agent,
    subagent_descriptions,
)
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts import engine as engine_contracts
from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.media.budget import AuthorizeRead
from apps.harness.media.context import hydrate_image_messages
from apps.harness.native.provider_steps import ModelBinding, NativeProviderSteps
from apps.harness.native.turn import NativeTurn, StepOutcome
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.composer import PromptInputs, compose_system_prompt
from apps.harness.prompts.max_steps import MAX_STEPS_TOOL_ERROR
from apps.harness.providers.base import ChatOptions, LLMMessage, Usage
from apps.harness.tools.base import ToolContext, ToolRegistry
from apps.harness.tools.invocation import (
    DispatchScope,
    PendingToolCall,
    PermissionAsk,
    ToolCallOutcome,
)
from apps.harness.tools.skill import deliver_message_skills

log = structlog.get_logger(__name__)

#: Max fingerprints kept for the doom-loop guard. The guard only reads
#: the last 3 entries, so trimming is behavior-preserving.
RECENT_CALLS_MAXLEN = 10

#: Notice appended when the provider stops a step via content filter.
#: Tool calls (if any) are skipped in that case.
CONTENT_FILTER_NOTICE = (
    "\n\n[Notice: the response was stopped by a content filter; "
    "tool calls were skipped.]"
)

#: Notice appended when a length stop survives the bounded retry.
LENGTH_TRUNCATION_NOTICE = (
    "\n\n[Notice: the response was truncated due to length limits.]"
)

#: Finish reasons that end the turn with the step's text and a notice.
_STOP_NOTICES = {
    "content_filter": CONTENT_FILTER_NOTICE,
    "length": LENGTH_TRUNCATION_NOTICE,
}

#: How many consecutive identical tool+input calls trigger doom-loop ask.
DOOM_LOOP_REPEATS = 3


@dataclass
class _Totals:
    """Usage summed over a turn and the usage of its last step."""

    last_step: Usage
    usage: Usage = field(default_factory=Usage)

    @classmethod
    def resume(cls, opts: engine_contracts.RunOptions) -> _Totals:
        """Start from the last step of the previous turn (first-step compaction)."""
        return cls(
            Usage(
                prompt_tokens=opts.last_step_prompt_tokens,
                completion_tokens=opts.last_step_completion_tokens,
                total_tokens=opts.last_step_total_tokens,
            )
        )

    def add(self, usage: Usage) -> None:
        """Count one finished step."""
        self.last_step = usage
        self.usage = self.usage.merge(usage)

    def result(
        self, output: str, steps: int, finish_reason: str
    ) -> engine_contracts.RunResult:
        """Return the turn's result with the summed usage and cost."""
        return engine_contracts.RunResult(
            output=output,
            steps=steps,
            usage=self.usage,
            cost=self.usage.cost,
            finish_reason=finish_reason,
        )


def _doom_loop(recent_calls: list[str], call: PendingToolCall) -> bool:
    """Record *call*; return whether it repeats the same call too often."""
    recent_calls.append(f"{call.name}:{json.dumps(call.arguments, sort_keys=True)}")
    recent_calls[:] = recent_calls[-RECENT_CALLS_MAXLEN:]
    return (
        len(recent_calls) >= DOOM_LOOP_REPEATS
        and len(set(recent_calls[-DOOM_LOOP_REPEATS:])) == 1
    )


class HarnessRunner(NativeProviderSteps):
    """Agentic loop: provider + tools + permissions + streaming events."""

    def __init__(
        self,
        *,
        models: ModelBinding,
        tools: ToolRegistry,
        evaluator: PermissionEvaluator | None = None,
        accessor: WorkspaceAccessor | None = None,
        emit: engine_contracts.EmitCallback | None = None,
    ) -> None:
        """Create a runner.

        Args:
            models: The resolver ``resolve(model_ref) -> ResolvedModel`` used for
                per-step adapter selection in multi-provider setups, and the
                optional per-request provider settings.
            tools: Registry of executable tools.
            evaluator: Base (global/org) permission evaluator.
            accessor: Workspace accessor for tools and context files.
            emit: Async callback receiving streaming event dicts.
        """
        self._resolve_model = models.resolve
        super().__init__(tools=tools, accessor=accessor, emit=emit, evaluator=evaluator)
        self._log = log
        self.chat_options = models.chat_options or ChatOptions()

    async def _send(self, event: dict[str, Any]) -> None:
        """Emit *event* without breaking the loop on emitter errors."""
        try:
            await self._emit(event)
        except Exception:
            # Event delivery is best effort; the turn goes on.
            log.warning(
                "emit_failed",
                event_type=event.get("type"),
                exc_info=True,
                secret_safe=True,
            )

    async def _run_step_tools(
        self, turn: NativeTurn, calls: list[PendingToolCall], step: int
    ) -> list[ToolCallOutcome]:
        """Execute *calls* concurrently; return outcomes in original order."""
        scope = turn.scope
        if scope is None:
            raise RuntimeError("Tool calls need an opened turn")
        doom_flags = [_doom_loop(turn.recent_calls, call) for call in calls]
        tasks = [
            asyncio.create_task(
                self._dispatch_tool_call(call, scope, step=step, doom_loop=doom_loop),
                name=f"harness-tool-{call.call_id}",
            )
            for call, doom_loop in zip(calls, doom_flags, strict=True)
        ]
        try:
            raw = await asyncio.gather(*tasks, return_exceptions=True)
        except asyncio.CancelledError:
            for task in tasks:
                # gather has already cancelled its children. Do not interrupt
                # their cancellation handlers a second time while they clean up.
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        return [
            await self._settled(call, item, step)
            for call, item in zip(calls, raw, strict=True)
        ]

    async def _settled(
        self,
        call: PendingToolCall,
        item: ToolCallOutcome | BaseException,
        step: int,
    ) -> ToolCallOutcome:
        """Turn a dispatch task's result into the call's outcome."""
        if not isinstance(item, BaseException):
            return item
        error: BaseException = item
        if isinstance(item, asyncio.CancelledError):
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise item
            # gather completed normally: only this tool was interrupted,
            # not the owning run. Preserve siblings and let the model recover.
            error = RuntimeError("Tool execution interrupted unexpectedly")
        log.warning(
            "tool_dispatch_failed",
            tool=call.name,
            call_id=call.call_id,
            error_type=type(error).__name__,
            exc_info=error,
            secret_safe=True,
        )
        await self._send_tool_error(call, step, str(error))
        return self._tool_error_outcome(call, f"Tool '{call.name}' failed: {error}")

    def _compaction_runner(self) -> HarnessRunner:
        """Return a fresh runner without event sink for the compaction agent."""
        return HarnessRunner(
            models=ModelBinding(self._resolve_model, self.chat_options),
            tools=self.tools,
            evaluator=self.evaluator,
            accessor=self.accessor,
            emit=None,
        )

    async def run(
        self,
        prompt: str,
        agent_name: str,
        model: str,
        mode: str = "build",
        opts: engine_contracts.RunOptions | None = None,
    ) -> engine_contracts.RunResult:
        """Run one agent turn and return the aggregated result.

        Args:
            prompt: User prompt for this turn.
            agent_name: Static agent definition name (unknown raises).
            model: Provider model identifier.
            mode: ``plan`` or ``build``.
            opts: Run settings (steps, history, permission callback).

        Returns:
            The final text, step count, summed usage/cost, and a finish
            reason (``stop`` | ``max_steps``).

        Raises:
            KeyError: For unknown agent names.
            ValueError: For invalid modes or empty prompts.
            asyncio.CancelledError: On abort (after emitting ``aborted``).
        """
        options = opts or engine_contracts.RunOptions()
        # Per-run once-approval cache: never shared across runs, even
        # when the caller reuses the same RunOptions object.
        options.once_approved = set()
        if mode not in ("plan", "build"):
            raise ValueError(f"Invalid mode '{mode}'; expected plan|build")
        if not prompt or not prompt.strip():
            raise ValueError("prompt must not be empty")
        agent = get_agent(agent_name)  # raises KeyError for unknown agents
        effective_model = model
        if agent.model_override == SMALL_MODEL and options.small_model:
            effective_model = options.small_model
        max_depth = options.max_depth if options.max_depth > 0 else DEFAULT_MAX_DEPTH
        depth = max(0, options.depth)
        if depth > max_depth:
            raise ValueError(f"depth {depth} exceeds max_depth {max_depth}")
        turn = NativeTurn(
            agent=agent,
            model=effective_model,
            mode=mode,
            opts=options,
            schemas=self._filtered_schemas(
                agent, mode, depth=depth, max_depth=max_depth
            ),
            cwd=options.cwd or HARNESS_WORKSPACE_ROOT,
            max_steps=options.max_steps or agent.steps,
            depth=depth,
            max_depth=max_depth,
        )
        try:
            return await self._run_turn(turn, prompt)
        except asyncio.CancelledError:
            await self._send({"type": "aborted", "reason": "cancelled"})
            raise

    async def _run_turn(
        self, turn: NativeTurn, prompt: str
    ) -> engine_contracts.RunResult:
        """Execute the step loop (cancellation handled by :meth:`run`)."""
        await self._open_turn(turn, prompt)
        totals = _Totals.resume(turn.opts)
        step = 0
        while True:
            step += 1
            outcome = await self._model_step(turn, step, totals)
            result = await self._conclusion(turn, step, outcome, totals)
            if result is not None:
                return result
            if outcome.calls:
                await self._tool_round(turn, step, outcome)

    async def _open_turn(self, turn: NativeTurn, prompt: str) -> None:
        """Compose the opening messages and the turn's tool scope."""
        catalog = turn.opts.skill_catalog
        composed = await compose_system_prompt(
            PromptInputs(
                agent=turn.agent,
                mode=turn.mode,
                tools=turn.schemas,
                subagents=subagent_descriptions(),
                accessor=self.accessor,
                cwd=turn.cwd,
                skill_catalog=[
                    (entry.identifier, entry.description) for entry in catalog.entries()
                ]
                if catalog
                else None,
            )
        )
        turn.messages = [
            LLMMessage(role="system", content=composed.system),
            *list(turn.opts.history or []),
            replace(
                await self._user_message(prompt, turn.opts.message_skills),
                message_id=turn.opts.current_user_message_id or "",
            ),
        ]
        turn.authorize_read = turn.opts.authorize_file_read or self._image_authorizer(
            turn
        )
        turn.messages = await self._hydrated(turn.messages, turn.authorize_read)
        turn.scope = DispatchScope(
            ctx=self._tool_context(turn),
            agent=turn.agent,
            mode=turn.mode,
            opts=turn.opts,
            depth=turn.depth,
            max_depth=turn.max_depth,
        )

    async def _user_message(self, text: str, skills: MessageSkills) -> LLMMessage:
        """Return a user message with the instructions of its selected skills."""
        context = (
            skills.context
            if self.accessor is None
            else await deliver_message_skills(self.accessor, skills)
        )
        return LLMMessage(role="user", content=text, skill_context=context)

    async def _hydrated(
        self, messages: list[LLMMessage], authorize_read: AuthorizeRead | None
    ) -> list[LLMMessage]:
        """Merge skills and authorized images into the message contents."""
        if self.accessor is None:
            return [
                replace(
                    message,
                    content=f"{message.skill_context}{message.content}",
                    skill_context="",
                )
                if message.skill_context
                else message
                for message in messages
            ]
        return await hydrate_image_messages(
            messages, self.accessor, authorize_read=authorize_read
        )

    def _image_authorizer(self, turn: NativeTurn) -> AuthorizeRead:
        """Gate referenced images through the turn's read permission."""

        async def authorize_image(path: str) -> bool:
            decision = self._decide(turn.agent, "read", path, turn.mode)
            if decision != "ask":
                return decision == "allow"
            ask = PermissionAsk("read", path, f"Read {path}", f"media-{path}")
            return await self._resolve_ask(ask, turn.opts)

        return authorize_image

    def _tool_context(self, turn: NativeTurn) -> ToolContext:
        """Return the context every tool call of *turn* runs in."""
        opts = turn.opts
        return ToolContext(
            session_id=opts.session_id or "session",
            workspace_id=opts.workspace_id or "workspace",
            accessor=self.accessor
            or MissingAccessor(workspace_id=opts.workspace_id or "workspace"),
            agent_name=turn.agent.name,
            directory=turn.cwd,
            depth=turn.depth,
            max_depth=turn.max_depth,
            model=turn.model,
            registry=self.tools,
            run_subagent=opts.run_subagent,
            on_question=opts.on_question,
            question_timeout=opts.question_timeout,
        )

    async def _model_step(
        self, turn: NativeTurn, step: int, totals: _Totals
    ) -> StepOutcome:
        """Run one provider step with first-step compaction and one length retry."""
        is_last = turn.is_last(step)
        if step == 1 and turn.overflowing(totals.last_step):
            turn.messages = await self._maybe_compact_history(turn)
        await self._send({"type": "step_start", "step": step})
        outcome = await self._provider_step_with_overflow_retry(
            turn, step, is_last_step=is_last
        )
        await self._count_step(totals, outcome.usage, step)
        if outcome.finish == "length":
            retried = await self._length_retry_once(turn, step, is_last_step=is_last)
            if retried is not None:
                outcome = retried
                await self._count_step(totals, retried.usage, step)
        return outcome

    async def _count_step(self, totals: _Totals, usage: Usage, step: int) -> None:
        """Add a step's usage to the totals and report it."""
        totals.add(usage)
        await self._send(
            {
                "type": "step_finish",
                "step": step,
                "tokens": {
                    "prompt_tokens": usage.prompt_tokens,
                    "completion_tokens": usage.completion_tokens,
                    "total_tokens": usage.total_tokens,
                },
                "cost": usage.cost,
            }
        )

    async def _conclusion(
        self, turn: NativeTurn, step: int, outcome: StepOutcome, totals: _Totals
    ) -> engine_contracts.RunResult | None:
        """Return the turn's result when *outcome* ends it, else None."""
        notice = _STOP_NOTICES.get(outcome.finish)
        if notice is not None:
            turn.messages.append(LLMMessage(role="assistant", content=outcome.text))
            return totals.result(f"{outcome.text}{notice}", step, outcome.finish)
        if turn.is_last(step):
            if outcome.calls:
                await self._reject_last_step_tools(outcome.calls, step)
            return totals.result(outcome.text, step, "max_steps")
        if outcome.calls:
            return None
        turn.messages.append(LLMMessage(role="assistant", content=outcome.text))
        steered = await self._take_steering(
            turn.opts, authorize_read=turn.authorize_read
        )
        if steered:
            # The user spoke while the model was answering: continue the
            # turn with their message instead of stopping.
            turn.messages.extend(steered)
            if turn.overflowing(outcome.usage):
                turn.messages = await self._maybe_compact_history(turn)
            return None
        if turn.overflowing(outcome.usage):
            # Summarize for the next turn; this one ends with its answer.
            await self._maybe_compact_history(turn)
        return totals.result(outcome.text, step, "stop")

    async def _tool_round(
        self, turn: NativeTurn, step: int, outcome: StepOutcome
    ) -> None:
        """Run a step's tool calls and prepare the conversation for the next step."""
        turn.messages.append(
            LLMMessage(
                role="assistant",
                content=outcome.text or None,
                tool_calls=[
                    {
                        "id": call.call_id,
                        "name": call.name,
                        "arguments": call.raw_arguments,
                    }
                    for call in outcome.calls
                ],
            )
        )
        outcomes = await self._run_step_tools(turn, outcome.calls, step)
        turn.messages.extend(item.message for item in outcomes)
        if turn.overflowing(outcome.usage):
            turn.messages = await self._maybe_compact_history(turn)
        # Plugins the agent (or the user) enabled or edited during this step
        # become usable with the next provider call.
        await self._refresh_plugins(turn)
        # Tool results must stay adjacent to their calls, so a steer joins the
        # conversation only after every outcome (and any compaction).
        turn.messages.extend(
            await self._take_steering(turn.opts, authorize_read=turn.authorize_read)
        )

    async def _refresh_plugins(self, turn: NativeTurn) -> None:
        """Pick up plugin changes made during the step."""
        if turn.opts.refresh_plugins is None:
            return
        change = await turn.opts.refresh_plugins()
        if not change:
            return
        if change.tools_changed:
            turn.schemas = self._filtered_schemas(
                turn.agent, turn.mode, depth=turn.depth, max_depth=turn.max_depth
            )
        turn.messages.append(LLMMessage(role="user", content=change.message()))

    async def _take_steering(
        self,
        opts: engine_contracts.RunOptions,
        *,
        authorize_read: AuthorizeRead | None = None,
    ) -> list[LLMMessage]:
        """Deliver queued steers and return them as user messages."""
        if opts.steering is None:
            return []
        steered: list[LLMMessage] = []
        for entry in await opts.steering.take():
            message = await self._user_message(entry.content, entry.skills)
            steered.extend(
                await self._hydrated(
                    [message], authorize_read or opts.authorize_file_read
                )
            )
        return steered

    async def _reject_last_step_tools(
        self, calls: list[PendingToolCall], step: int
    ) -> None:
        """Fail leaked last-step tool calls without executing them."""
        for call in calls:
            await self._send_tool_error(call, step, MAX_STEPS_TOOL_ERROR)
