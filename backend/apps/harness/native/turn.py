"""The settings and evolving state of one native agent turn."""

from __future__ import annotations

from dataclasses import dataclass, field

from apps.harness.access.base import HARNESS_WORKSPACE_ROOT
from apps.harness.agents.definitions import AgentDefinition
from apps.harness.compaction import ModelLimits, is_overflow
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts import engine as engine_contracts
from apps.harness.media.budget import AuthorizeRead
from apps.harness.providers.base import ChatOptions, LLMMessage, ToolSchema, Usage
from apps.harness.tools.invocation import DispatchScope, PendingToolCall


@dataclass
class NativeTurn:
    """One agent turn: role, model, mode, limits and the conversation so far.

    ``messages`` is replaced when history is compacted; ``schemas`` when
    plugins change the tool set. ``scope`` and ``authorize_read`` are set
    once the turn's opening messages are composed.
    """

    agent: AgentDefinition
    model: str
    mode: str
    opts: engine_contracts.RunOptions
    schemas: list[ToolSchema]
    cwd: str = HARNESS_WORKSPACE_ROOT
    max_steps: int | None = None
    depth: int = 0
    max_depth: int = DEFAULT_MAX_DEPTH
    messages: list[LLMMessage] = field(default_factory=list[LLMMessage])
    recent_calls: list[str] = field(default_factory=list[str])
    authorize_read: AuthorizeRead | None = None
    scope: DispatchScope | None = None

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
