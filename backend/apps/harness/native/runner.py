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
from typing import Any, Protocol

import structlog

from apps.harness.access.base import (
    HARNESS_WORKSPACE_ROOT,
    MissingAccessor,
    WorkspaceAccessor,
)
from apps.harness.agents.definitions import (
    SMALL_MODEL,
    AgentDefinition,
    get_agent,
    subagent_descriptions,
)
from apps.harness.compaction import (
    ModelLimits,
    is_overflow,
)
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts import engine as engine_contracts
from apps.harness.media.budget import AuthorizeRead
from apps.harness.media.context import hydrate_image_messages
from apps.harness.native.provider_steps import NativeProviderSteps
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.prompts.composer import PromptInputs, compose_system_prompt
from apps.harness.prompts.max_steps import MAX_STEPS_TOOL_ERROR
from apps.harness.provider_accounts.resolver import ResolvedModel
from apps.harness.providers.base import (
    ChatOptions,
    LLMMessage,
    Usage,
)
from apps.harness.tools.base import ToolContext, ToolRegistry
from apps.harness.tools.invocation import (
    AuthorizedToolDispatcher,
    PendingToolCall,
    ToolCallOutcome,
)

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

#: How many consecutive identical tool+input calls trigger doom-loop ask.
DOOM_LOOP_REPEATS = 3


class ModelResolver(Protocol):
    """Resolve a model ref to an adapter plus bare provider model id."""

    def __call__(self, model_ref: str) -> ResolvedModel:
        """Return provider adapter and limits for *model_ref*."""
        ...


def _is_last_step(step: int, max_steps: int | None) -> bool:
    """Return True when *step* is the optional configured last step."""
    return max_steps is not None and step >= max_steps


class HarnessRunner(NativeProviderSteps, AuthorizedToolDispatcher):
    """Agentic loop: provider + tools + permissions + streaming events."""

    def __init__(
        self,
        *,
        model_resolver: ModelResolver,
        tools: ToolRegistry,
        evaluator: PermissionEvaluator | None = None,
        accessor: WorkspaceAccessor | None = None,
        emit: engine_contracts.EmitCallback | None = None,
        chat_options: ChatOptions | None = None,
    ) -> None:
        """Create a runner.

        Args:
            model_resolver: Callable ``resolve(model_ref) -> ResolvedModel`` used
                for per-step adapter selection in multi-provider setups.
            tools: Registry of executable tools.
            evaluator: Base (global/org) permission evaluator.
            accessor: Workspace accessor for tools and context files.
            emit: Async callback receiving streaming event dicts.
            chat_options: Optional per-request provider settings.
        """
        self._resolve_model = model_resolver
        super().__init__(tools=tools, accessor=accessor, emit=emit, evaluator=evaluator)
        self._log = log
        self.chat_options = chat_options or ChatOptions()

    async def _send(self, event: dict[str, Any]) -> None:
        """Emit *event* without breaking the loop on emitter errors."""
        try:
            await self._emit(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover -- defensive
            log.warning("emit_failed", error=str(exc), event_type=event.get("type"))

    async def _run_step_tools(
        self,
        *,
        calls: list[PendingToolCall],
        recent_calls: list[str],
        ctx: ToolContext,
        agent: AgentDefinition,
        mode: str,
        step: int,
        depth: int,
        max_depth: int,
        opts: engine_contracts.RunOptions,
    ) -> list[ToolCallOutcome]:
        """Execute *calls* concurrently; return outcomes in original order."""
        doom_flags: list[bool] = []
        for call in calls:
            fingerprint = f"{call.name}:{json.dumps(call.arguments, sort_keys=True)}"
            recent_calls.append(fingerprint)
            recent_calls[:] = recent_calls[-RECENT_CALLS_MAXLEN:]
            doom_flags.append(
                len(recent_calls) >= DOOM_LOOP_REPEATS
                and len(set(recent_calls[-DOOM_LOOP_REPEATS:])) == 1
            )
        tasks = [
            asyncio.create_task(
                self._dispatch_tool_call(
                    call=call,
                    ctx=ctx,
                    agent=agent,
                    mode=mode,
                    step=step,
                    depth=depth,
                    max_depth=max_depth,
                    doom_loop=doom_loop,
                    opts=opts,
                ),
                name=f"harness-tool-{call.call_id}",
            )
            for call, doom_loop in zip(calls, doom_flags)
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
        outcomes: list[ToolCallOutcome] = []
        for call, item in zip(calls, raw):
            if isinstance(item, asyncio.CancelledError):
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise item
                # gather completed normally: only this tool was interrupted,
                # not the owning run. Preserve siblings and let the model recover.
                item = RuntimeError("Tool execution interrupted unexpectedly")
            if isinstance(item, BaseException):
                log.warning(
                    "tool_dispatch_failed",
                    tool=call.name,
                    call_id=call.call_id,
                    error=str(item),
                )
                await self._send(
                    {
                        "type": "tool_error",
                        "step": step,
                        "call_id": call.call_id,
                        "queued_id": call.queued_id,
                        "tool": call.name,
                        "error": str(item),
                    }
                )
                outcomes.append(
                    self._tool_error_outcome(call, f"Tool '{call.name}' failed: {item}")
                )
                continue
            outcomes.append(item)
        return outcomes

    def _compaction_runner(self) -> HarnessRunner:
        """Return a fresh runner without event sink for the compaction agent."""
        return HarnessRunner(
            model_resolver=self._resolve_model,
            tools=self.tools,
            evaluator=self.evaluator,
            accessor=self.accessor,
            emit=None,
            chat_options=self.chat_options,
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
        max_steps = options.max_steps or agent.steps
        max_depth = options.max_depth if options.max_depth > 0 else DEFAULT_MAX_DEPTH
        depth = max(0, options.depth)
        if depth > max_depth:
            raise ValueError(f"depth {depth} exceeds max_depth {max_depth}")
        cwd = options.cwd or HARNESS_WORKSPACE_ROOT

        try:
            return await self._run_inner(
                prompt=prompt,
                agent=agent,
                model=effective_model,
                mode=mode,
                opts=options,
                cwd=cwd,
                max_steps=max_steps,
                depth=depth,
                max_depth=max_depth,
            )
        except asyncio.CancelledError:
            await self._send({"type": "aborted", "reason": "cancelled"})
            raise

    async def _run_inner(
        self,
        *,
        prompt: str,
        agent: AgentDefinition,
        model: str,
        mode: str,
        opts: engine_contracts.RunOptions,
        cwd: str,
        max_steps: int | None,
        depth: int = 0,
        max_depth: int = DEFAULT_MAX_DEPTH,
    ) -> engine_contracts.RunResult:
        """Execute the step loop (cancellation handled by :meth:`run`)."""
        schemas = self._filtered_schemas(agent, mode, depth=depth, max_depth=max_depth)
        catalog = opts.skill_catalog
        composed = await compose_system_prompt(
            PromptInputs(
                agent=agent,
                mode=mode,
                tools=schemas,
                subagents=subagent_descriptions(),
                accessor=self.accessor,
                cwd=cwd,
                skills=list(opts.skills or []),
                skill_catalog=[
                    (entry.identifier, entry.description) for entry in catalog.entries()
                ]
                if catalog
                else None,
            )
        )
        messages: list[LLMMessage] = [
            LLMMessage(role="system", content=composed.system),
            *list(opts.history or []),
            LLMMessage(
                role="user",
                content=prompt,
                message_id=opts.current_user_message_id or "",
            ),
        ]

        async def authorize_image(path: str) -> bool:
            decision = self._decide(agent, "read", path, mode)
            if decision != "ask":
                return decision == "allow"
            return await self._resolve_ask(
                tool_name="read",
                action=path,
                title=f"Read {path}",
                call_id=f"media-{path}",
                step=0,
                doom_loop=False,
                opts=opts,
            )

        authorize_read = opts.authorize_file_read or authorize_image
        if self.accessor is not None:
            messages = await hydrate_image_messages(
                messages, self.accessor, authorize_read=authorize_read
            )
        ctx = ToolContext(
            session_id=opts.session_id or "session",
            workspace_id=opts.workspace_id or "workspace",
            accessor=self.accessor
            or MissingAccessor(workspace_id=opts.workspace_id or "workspace"),
            agent_name=agent.name,
            directory=cwd,
            depth=depth,
            max_depth=max_depth,
            model=model,
            registry=self.tools,
            run_subagent=opts.run_subagent,
            on_question=opts.on_question,
            question_timeout=opts.question_timeout,
        )

        total_usage = Usage()
        total_cost = 0.0
        recent_calls: list[str] = []
        limits = ModelLimits(
            context_length=opts.context_length,
            max_output_tokens=opts.max_output_tokens,
        )
        last_step_prompt = opts.last_step_prompt_tokens
        last_step_completion = opts.last_step_completion_tokens
        last_step_total = opts.last_step_total_tokens

        step = 0
        while True:
            step += 1
            is_last = _is_last_step(step, max_steps)
            if step == 1 and is_overflow(
                prompt_tokens=last_step_prompt,
                completion_tokens=last_step_completion,
                total_tokens=last_step_total,
                limits=limits,
                auto=opts.auto_compact,
            ):
                messages = await self._maybe_compact_history(
                    messages=messages,
                    agent=agent,
                    model=model,
                    mode=mode,
                    opts=opts,
                    limits=limits,
                )
            await self._send({"type": "step_start", "step": step})
            (
                text,
                calls,
                usage,
                messages,
                finish_reason,
            ) = await self._provider_step_with_overflow_retry(
                model=model,
                messages=messages,
                schemas=schemas,
                step=step,
                agent=agent,
                mode=mode,
                opts=opts,
                is_last_step=is_last,
            )
            last_step_prompt = usage.prompt_tokens
            last_step_completion = usage.completion_tokens
            last_step_total = usage.total_tokens
            total_usage = total_usage.merge(usage)
            total_cost = total_usage.cost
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
            if finish_reason == "length":
                (
                    text,
                    calls,
                    retry_usage,
                    messages,
                    finish_reason,
                ) = await self._length_retry_once(
                    model=model,
                    messages=messages,
                    schemas=schemas,
                    step=step,
                    agent=agent,
                    mode=mode,
                    opts=opts,
                    text=text,
                    calls=calls,
                    usage=usage,
                    is_last_step=is_last,
                )
                if retry_usage is not None:
                    usage = retry_usage
                    last_step_prompt = usage.prompt_tokens
                    last_step_completion = usage.completion_tokens
                    last_step_total = usage.total_tokens
                    total_usage = total_usage.merge(usage)
                    total_cost = total_usage.cost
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
            if finish_reason == "content_filter":
                messages.append(LLMMessage(role="assistant", content=text))
                return engine_contracts.RunResult(
                    output=f"{text}{CONTENT_FILTER_NOTICE}",
                    steps=step,
                    usage=total_usage,
                    cost=total_cost,
                    finish_reason="content_filter",
                )
            if finish_reason == "length":
                messages.append(LLMMessage(role="assistant", content=text))
                return engine_contracts.RunResult(
                    output=f"{text}{LENGTH_TRUNCATION_NOTICE}",
                    steps=step,
                    usage=total_usage,
                    cost=total_cost,
                    finish_reason="length",
                )
            if is_last:
                if calls:
                    await self._reject_last_step_tools(calls, step)
                return engine_contracts.RunResult(
                    output=text,
                    steps=step,
                    usage=total_usage,
                    cost=total_cost,
                    finish_reason="max_steps",
                )
            if not calls:
                messages.append(LLMMessage(role="assistant", content=text))
                steered = await self._take_steering(opts, authorize_read=authorize_read)
                if steered:
                    # The user spoke while the model was answering: continue
                    # the turn with their message instead of stopping.
                    messages.extend(steered)
                    if is_overflow(
                        prompt_tokens=usage.prompt_tokens,
                        completion_tokens=usage.completion_tokens,
                        total_tokens=usage.total_tokens,
                        limits=limits,
                        auto=opts.auto_compact,
                    ):
                        messages = await self._maybe_compact_history(
                            messages=messages,
                            agent=agent,
                            model=model,
                            mode=mode,
                            opts=opts,
                            limits=limits,
                        )
                    continue
                if is_overflow(
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    total_tokens=usage.total_tokens,
                    limits=limits,
                    auto=opts.auto_compact,
                ):
                    await self._maybe_compact_history(
                        messages=messages,
                        agent=agent,
                        model=model,
                        mode=mode,
                        opts=opts,
                        limits=limits,
                    )
                return engine_contracts.RunResult(
                    output=text,
                    steps=step,
                    usage=total_usage,
                    cost=total_cost,
                    finish_reason="stop",
                )
            messages.append(
                LLMMessage(
                    role="assistant",
                    content=text or None,
                    tool_calls=[
                        {
                            "id": call.call_id,
                            "name": call.name,
                            "arguments": call.raw_arguments,
                        }
                        for call in calls
                    ],
                )
            )
            outcomes = await self._run_step_tools(
                calls=calls,
                recent_calls=recent_calls,
                ctx=ctx,
                agent=agent,
                mode=mode,
                step=step,
                depth=depth,
                max_depth=max_depth,
                opts=opts,
            )
            for outcome in outcomes:
                messages.append(outcome.message)
            if is_overflow(
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
                limits=limits,
                auto=opts.auto_compact,
            ):
                messages = await self._maybe_compact_history(
                    messages=messages,
                    agent=agent,
                    model=model,
                    mode=mode,
                    opts=opts,
                    limits=limits,
                )
            # Plugins the agent (or the user) enabled or edited during this
            # step become usable with the next provider call.
            if opts.refresh_plugins is not None:
                change = await opts.refresh_plugins()
                if change:
                    if change.tools_changed:
                        schemas = self._filtered_schemas(
                            agent, mode, depth=depth, max_depth=max_depth
                        )
                    messages.append(LLMMessage(role="user", content=change.message()))
            # Tool results must stay adjacent to their calls, so a steer joins
            # the conversation only after every outcome (and any compaction).
            messages.extend(
                await self._take_steering(opts, authorize_read=authorize_read)
            )

    async def _take_steering(
        self,
        opts: engine_contracts.RunOptions,
        *,
        authorize_read: AuthorizeRead | None = None,
    ) -> list[LLMMessage]:
        """Deliver queued steers and return them as user messages."""
        if opts.steering is None:
            return []
        entries = await opts.steering.take()
        steered: list[LLMMessage] = []
        for entry in entries:
            content: Any = entry.content
            if self.accessor is not None:
                hydrated = await hydrate_image_messages(
                    [LLMMessage(role="user", content=content)],
                    self.accessor,
                    authorize_read=authorize_read or opts.authorize_file_read,
                )
                content = hydrated[0].content
            steered.append(LLMMessage(role="user", content=content))
        return steered

    async def _reject_last_step_tools(
        self, calls: list[PendingToolCall], step: int
    ) -> None:
        """Fail leaked last-step tool calls without executing them."""
        for call in calls:
            await self._send(
                {
                    "type": "tool_error",
                    "step": step,
                    "call_id": call.call_id,
                    "queued_id": call.queued_id,
                    "tool": call.name,
                    "error": MAX_STEPS_TOOL_ERROR,
                }
            )
