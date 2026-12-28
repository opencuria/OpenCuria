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

When its worker wants to end, a turn pauses at a safe point (see
:mod:`apps.harness.contracts.handover`) and returns its state; another
worker's runner continues it from ``RunOptions.resume``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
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
from apps.harness.contracts.handover import RunPausing
from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.media.budget import AuthorizeRead
from apps.harness.media.context import hydrate_image_messages
from apps.harness.native.carry import pause_turn, resume_turn
from apps.harness.native.provider_steps import ModelBinding, NativeProviderSteps
from apps.harness.native.turn import NativeTurn, RoundCall, StepOutcome, Totals
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.composer import PromptInputs, compose_system_prompt
from apps.harness.prompts.max_steps import MAX_STEPS_TOOL_ERROR
from apps.harness.providers.base import ChatOptions, LLMMessage, Usage
from apps.harness.tools.base import ToolContext, ToolRegistry
from apps.harness.tools.invocation import (
    DispatchScope,
    PendingToolCall,
    PermissionAsk,
)
from apps.harness.tools.skill import deliver_message_skills
from common.task_stops import cancel_once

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
        """Emit *event*; the turn only goes on without what it can spare.

        Raises:
            EventNotStoredError: When the event records what the turn did.
        """
        kind = str(event.get("type"))
        try:
            await self._emit(event)
        except Exception as exc:
            if kind in engine_contracts.DURABLE_EVENTS:
                raise engine_contracts.EventNotStoredError(kind) from exc
            # Delivering anything else is best effort; the turn goes on.
            log.warning("emit_failed", event_type=kind, exc_info=True, secret_safe=True)

    async def _run_step_tools(self, turn: NativeTurn) -> None:
        """Execute the round's unfinished calls concurrently.

        Meanwhile the turn may leave this worker as soon as every call that is
        left only waits.
        """
        scope, pause = turn.scope, turn.opts.pause
        if scope is None:
            raise RuntimeError("Tool calls need an opened turn")
        running: set[asyncio.Task[None]] = set()
        stopping = asyncio.Event()
        for item in turn.round:
            if item.result is not None:
                continue
            pause.begin()
            task = asyncio.create_task(
                self._run_call(item, scope, turn.step, stopping),
                name=f"harness-tool-{item.call.call_id}",
            )
            task.add_done_callback(lambda _task: pause.end())
            running.add(task)
        try:
            with pause.resting():
                while running:
                    done, _ = await asyncio.wait(
                        running, return_when=asyncio.FIRST_COMPLETED
                    )
                    running -= done
                    for task in done:
                        error = task.exception()
                        if error is not None and not isinstance(error, RunPausing):
                            raise error
        finally:
            stopping.set()
            for task in running:
                cancel_once(task)
            # A second stop does not interrupt their cleanup again.
            await asyncio.gather(*running, return_exceptions=True)

    async def _run_call(
        self,
        item: RoundCall,
        scope: DispatchScope,
        step: int,
        stopping: asyncio.Event,
    ) -> None:
        """Run one call; its failure becomes the result the model sees.

        Raises:
            EventNotStoredError: When what the call did could not be stored.
        """
        call = item.call
        try:
            outcome = await self._dispatch_tool_call(call, scope, step=step)
        except engine_contracts.EventNotStoredError:
            raise
        except asyncio.CancelledError:
            if stopping.is_set():
                raise
            # Only this tool was interrupted, not the owning run. Preserve
            # siblings and let the model recover.
            error = "Tool execution interrupted unexpectedly"
            log.warning("tool_interrupted", tool=call.name, call_id=call.call_id)
        except Exception as exc:
            error = str(exc)
            log.warning(
                "tool_dispatch_failed",
                tool=call.name,
                call_id=call.call_id,
                error_type=type(exc).__name__,
                exc_info=True,
                secret_safe=True,
            )
        else:
            item.result = outcome.message
            return
        await self._send_tool_error(call, step, error)
        item.result = self._tool_error_outcome(
            call, f"Tool '{call.name}' failed: {error}"
        ).message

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
            reason (``stop`` | ``max_steps``); a turn that paused for another
            worker returns ``HANDOVER_FINISH`` and its state.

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
        if options.resume is None and not (prompt or "").strip():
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
            totals=Totals.begin(options),
            cwd=options.cwd or HARNESS_WORKSPACE_ROOT,
            max_steps=options.max_steps or agent.steps,
            depth=depth,
            max_depth=max_depth,
        )
        try:
            if options.resume is None:
                turn.messages = await self._opening_messages(turn, prompt)
            else:
                resume_turn(turn, options.resume)
            return await self._run_turn(turn)
        except RunPausing:
            return pause_turn(turn)
        except asyncio.CancelledError:
            await self._send({"type": "aborted", "reason": "cancelled"})
            raise

    async def _run_turn(self, turn: NativeTurn) -> engine_contracts.RunResult:
        """Execute the step loop (stops and pauses are handled by :meth:`run`).

        Whatever was done is in *turn* before the loop may pause, so a resumed
        turn enters here again and finds only what is left to do.
        """
        turn.authorize_read = turn.opts.authorize_file_read or self._image_authorizer(
            turn
        )
        turn.scope = DispatchScope(
            ctx=self._tool_context(turn),
            agent=turn.agent,
            mode=turn.mode,
            opts=turn.opts,
            depth=turn.depth,
            max_depth=turn.max_depth,
        )
        if turn.opening:
            await self._load_opening_images(turn)
        while True:
            if turn.round:
                await self._finish_round(turn)
            await self._join_arrivals(turn)
            await turn.opts.pause.clearance()
            step = turn.step + 1
            outcome = await self._model_step(turn, step)
            # Until here the turn may leave, and the next worker begins the step anew.
            turn.step = step
            result = await self._conclusion(turn, step, outcome)
            if result is not None:
                return result

    async def _opening_messages(
        self, turn: NativeTurn, prompt: str
    ) -> list[LLMMessage]:
        """Compose the turn's first messages; their images are not loaded yet."""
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
        return [
            LLMMessage(role="system", content=composed.system),
            *list(turn.opts.history or []),
            replace(
                await self._user_message(prompt, turn.opts.message_skills),
                message_id=turn.opts.current_user_message_id or "",
            ),
        ]

    async def _load_opening_images(self, turn: NativeTurn) -> None:
        """Load the images the opening messages refer to; the user may be asked."""
        turn.messages = await self._hydrated(turn.messages, turn.authorize_read)
        turn.opening = False
        turn.refused_reads.clear()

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
            if path in turn.refused_reads:
                return False
            ask = PermissionAsk(
                "read",
                path,
                f"Read {path}",
                f"media-{path}",
                # A resumed turn may have left while it asked for this image.
                repeated=turn.opts.resume is not None
                and ("read", path) not in turn.opts.once_approved,
            )
            approved = await self._resolve_ask(ask, turn.opts)
            if not approved:
                turn.refused_reads.add(path)
            return approved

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

    async def _model_step(self, turn: NativeTurn, step: int) -> StepOutcome:
        """Run one provider step with first-step compaction and one length retry."""
        is_last = turn.is_last(step)
        if step == 1 and turn.overflowing(turn.totals.last_step):
            turn.messages = await self._maybe_compact_history(turn)
        await self._send({"type": "step_start", "step": step})
        outcome = await self._provider_step_with_overflow_retry(
            turn, step, is_last_step=is_last
        )
        await self._count_step(turn, outcome.usage, step)
        if outcome.finish == "length":
            retried = await self._length_retry_once(turn, step, is_last_step=is_last)
            if retried is not None:
                outcome = retried
                await self._count_step(turn, retried.usage, step)
        return outcome

    async def _count_step(self, turn: NativeTurn, usage: Usage, step: int) -> None:
        """Add a step's usage to the totals and report it."""
        turn.totals.add(usage)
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
        self, turn: NativeTurn, step: int, outcome: StepOutcome
    ) -> engine_contracts.RunResult | None:
        """Return the turn's result when *outcome* ends it, else what comes next."""
        notice = _STOP_NOTICES.get(outcome.finish)
        if notice is not None:
            turn.messages.append(LLMMessage(role="assistant", content=outcome.text))
            return turn.totals.result(f"{outcome.text}{notice}", step, outcome.finish)
        if turn.is_last(step):
            if outcome.calls:
                await self._reject_last_step_tools(outcome.calls, step)
            return turn.totals.result(outcome.text, step, "max_steps")
        if outcome.calls:
            self._open_round(turn, outcome)
            return None
        turn.messages.append(LLMMessage(role="assistant", content=outcome.text))
        overflowing = turn.overflowing(outcome.usage)
        if await self._take_steering(turn):
            # The user spoke while the model was answering: continue the
            # turn with their message instead of stopping.
            turn.compaction_due = overflowing
            return None
        if overflowing:
            # Summarize for the next turn; this one ends with its answer.
            await self._maybe_compact_history(turn, ended=True)
        return turn.totals.result(outcome.text, step, "stop")

    @staticmethod
    def _open_round(turn: NativeTurn, outcome: StepOutcome) -> None:
        """Add a step's tool calls to the conversation; none has started yet."""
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
        for call in outcome.calls:
            call.doom_loop = _doom_loop(turn.recent_calls, call)
        turn.round = [RoundCall(call) for call in outcome.calls]

    async def _finish_round(self, turn: NativeTurn) -> None:
        """Run what is left of the round and add its results to the conversation."""
        await self._run_step_tools(turn)
        turn.messages.extend(item.result for item in turn.round if item.result)
        turn.round = []
        if turn.overflowing(turn.totals.last_step):
            turn.messages = await self._maybe_compact_history(turn)
        # Plugins the agent (or the user) enabled or edited during this step
        # become usable with the next provider call.
        await self._refresh_plugins(turn)
        await self._take_steering(turn)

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

    @staticmethod
    async def _take_steering(turn: NativeTurn) -> bool:
        """Take queued steers over into the transcript; return whether any came."""
        if turn.opts.steering is None:
            return False
        entries = await turn.opts.steering.take()
        turn.arrived.extend(entries)
        return bool(entries)

    async def _join_arrivals(self, turn: NativeTurn) -> None:
        """Add what arrived since the last step to the conversation.

        Tool results must stay adjacent to their calls, so a steer joins only
        after every outcome (and any compaction). The user may be asked for the
        images it refers to.
        """
        if turn.compaction_due and not turn.arrived:
            # The last worker left before this summary. The rest joins after it, as it
            # would have there: a summary keeps only the last user message as it is.
            await self._make_due_summary(turn)
            await self._take_steering(turn)
        if turn.notice:
            turn.messages.append(LLMMessage(role="user", content=turn.notice))
            turn.notice = ""
        steers: list[LLMMessage] = []
        for entry in turn.arrived:
            steer = await self._user_message(entry.content, entry.skills)
            steers.extend(await self._hydrated([steer], turn.authorize_read))
        turn.messages.extend(steers)
        turn.arrived = []
        turn.refused_reads.clear()
        await self._make_due_summary(turn)

    async def _make_due_summary(self, turn: NativeTurn) -> None:
        """Summarize the conversation if that was put off."""
        if turn.compaction_due:
            turn.compaction_due = False
            turn.messages = await self._maybe_compact_history(turn)

    async def _reject_last_step_tools(
        self, calls: list[PendingToolCall], step: int
    ) -> None:
        """Fail leaked last-step tool calls without executing them."""
        for call in calls:
            await self._send_tool_error(call, step, MAX_STEPS_TOOL_ERROR)
