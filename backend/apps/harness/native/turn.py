"""The settings and evolving state of one native agent turn."""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.harness.access.base import HARNESS_WORKSPACE_ROOT
from apps.harness.agents.definitions import AgentDefinition
from apps.harness.compaction import ModelLimits, is_overflow
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts import engine as engine_contracts
from apps.harness.contracts.steering import SteerEntry
from apps.harness.media.budget import AuthorizeRead
from apps.harness.providers.base import ChatOptions, LLMMessage, ToolSchema, Usage
from apps.harness.tools.invocation import DispatchScope, PendingToolCall


@dataclass
class Totals:
    """Usage summed over a turn and the usage of its last step."""

    last_step: Usage
    usage: Usage = field(default_factory=Usage)

    @classmethod
    def begin(cls, opts: engine_contracts.RunOptions) -> Totals:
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


@dataclass
class RoundCall:
    """One tool call of the open round and, once it is done, its message."""

    call: PendingToolCall
    result: LLMMessage | None = None


@dataclass
class NativeTurn:
    """One agent turn: role, model, mode, limits and the conversation so far.

    ``messages`` is replaced when history is compacted; ``schemas`` when
    plugins change the tool set. ``scope`` and ``authorize_read`` are set
    before the first step. What evolves here is all that the turn needs to go
    on in another worker (:mod:`apps.harness.native.carry`).
    """

    agent: AgentDefinition
    model: str
    mode: str
    opts: engine_contracts.RunOptions
    schemas: list[ToolSchema]
    totals: Totals = field(default_factory=lambda: Totals(Usage()))
    cwd: str = HARNESS_WORKSPACE_ROOT
    max_steps: int | None = None
    depth: int = 0
    max_depth: int = DEFAULT_MAX_DEPTH
    messages: list[LLMMessage] = field(default_factory=list[LLMMessage])
    recent_calls: list[str] = field(default_factory=list[str])
    authorize_read: AuthorizeRead | None = None
    scope: DispatchScope | None = None
    #: Provider steps completed so far.
    step: int = 0
    #: The opening messages are composed, their images are not loaded yet.
    opening: bool = True
    #: Tool calls of the last step until all of them have a result.
    round: list[RoundCall] = field(default_factory=list[RoundCall])
    #: Steers in the transcript that are not in ``messages`` yet.
    arrived: list[SteerEntry] = field(default_factory=list[SteerEntry])
    #: Summarize before the next step, once the arrived steers have joined.
    compaction_due: bool = False
    #: Images the user refused while the messages that show them are prepared.
    refused_reads: set[str] = field(default_factory=set[str])
    #: What the model must know about a change that happened between two steps.
    notice: str = ""

    @property
    def limits(self) -> ModelLimits:
        """Return the context and output limits of the turn's model."""
        return ModelLimits(
            context_length=self.opts.context_length,
            max_output_tokens=self.opts.max_output_tokens,
        )

    def is_last(self, step: int) -> bool:
        """Return True when *step* is the optional configured last step."""
        return self.max_steps is not None and step >= self.max_steps

    def overflowing(self, usage: Usage) -> bool:
        """Return whether a step with *usage* calls for automatic compaction."""
        return is_overflow(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            limits=self.limits,
            auto=self.opts.auto_compact,
        )


@dataclass(frozen=True)
class StepRequest:
    """What one provider call sends: messages, tools and chat options."""

    messages: list[LLMMessage]
    schemas: list[ToolSchema]
    chat_options: ChatOptions


@dataclass
class StepOutcome:
    """What one provider step produced."""

    text: str
    calls: list[PendingToolCall]
    usage: Usage
    finish: str
