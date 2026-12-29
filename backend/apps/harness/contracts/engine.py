"""Shared execution contract for harness engines.

The service, native loop and external engines depend on these execution values;
this module never imports an engine implementation or application orchestration.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from apps.harness.access.base import HARNESS_WORKSPACE_ROOT
from apps.harness.constants import DEFAULT_MAX_DEPTH
from apps.harness.contracts.handover import PauseGate
from apps.harness.contracts.message_skills import NO_MESSAGE_SKILLS, MessageSkills
from apps.harness.contracts.steering import SteeringChannel
from apps.harness.json_types import JsonObject
from apps.harness.providers.base import LLMMessage, Usage
from apps.plugins.services.skill_documents import SkillPackage

#: Events that record what a turn did. An engine must not go on without them;
#: storing one again after a failed attempt changes nothing.
DURABLE_EVENTS = frozenset(
    {
        "step_start",
        "step_finish",
        "tool_queued",
        "tool_started",
        "tool_completed",
        "tool_error",
        "patch",
        "compaction",
        "subtask_started",
        "subtask_finished",
    }
)

EmitCallback = Callable[[dict[str, Any]], Awaitable[None]]
PermissionCallback = Callable[..., Awaitable[str]]
QuestionCallback = Callable[..., Awaitable[list[Any]]]


class EventNotStoredError(RuntimeError):
    """What a turn did could not be stored, so the turn ends here."""

    def __init__(self, event_type: str) -> None:
        super().__init__(
            "OpenCuria could not store what this run did, so the run ended. Send "
            f"another message to continue. ({event_type})"
        )


@dataclass
class RunOptions:
    """Per-turn settings shared by all harness engines."""

    max_steps: int | None = None
    history: list[LLMMessage] = field(default_factory=list[LLMMessage])
    session_id: str = ""
    workspace_id: str = ""
    organization_id: str = ""
    cwd: str = HARNESS_WORKSPACE_ROOT
    small_model: str = ""
    #: Skills the user selected for this prompt (``contracts.message_skills``).
    message_skills: MessageSkills = NO_MESSAGE_SKILLS
    #: Plugin skills an external engine offers its agent to load on demand.
    skills: list[SkillPackage] = field(default_factory=list[SkillPackage])
    permission_timeout: float | None = None
    question_timeout: float | None = None
    auto_approve: bool = False
    on_permission: PermissionCallback | None = None
    on_question: QuestionCallback | None = None
    authorize_file_read: Callable[[str], Awaitable[bool]] | None = None
    #: Effort an external engine runs with (its own scale; native runs use "").
    reasoning_effort: str = ""
    run_subagent: Any | None = None
    depth: int = 0
    max_depth: int = DEFAULT_MAX_DEPTH
    # Per-run cache of once-approved (tool, action) pairs, reset at
    # the start of every run() call. ``always`` continues to flow
    # through the allowlist/service; this set only suppresses repeat
    # ``once`` callbacks for identical calls in one run (never shared
    # across runs, even when RunOptions is reused).
    once_approved: set[tuple[str, str]] = field(default_factory=set[tuple[str, str]])
    context_length: int = 0
    max_output_tokens: int = 0
    auto_compact: bool = True
    current_user_message_id: str = ""
    last_step_prompt_tokens: int = 0
    last_step_completion_tokens: int = 0
    last_step_total_tokens: int = 0
    #: Queue of user messages the model should see mid-run (root runs only).
    steering: SteeringChannel | None = None
    #: Loadable plugin skills (``apps.harness.tools.skill.SkillCatalog``);
    #: the native engine lists them and loads bodies with the skill tool.
    skill_catalog: Any | None = None
    #: Async callback returning a truthy change object (with ``message()``
    #: and ``tools_changed``) when plugins changed mid-run, else ``None``.
    refresh_plugins: Callable[[], Awaitable[Any]] | None = None
    #: Tells the engine when to pause the turn for another worker; only
    #: engines that support it look at it.
    pause: PauseGate = field(default_factory=PauseGate)
    #: State the engine returned in another worker; the turn goes on from it.
    resume: JsonObject | None = None


@dataclass
class RunResult:
    """Aggregated outcome of one harness engine turn."""

    output: str
    steps: int
    usage: Usage
    cost: float
    finish_reason: str
    metadata: dict[str, Any] = field(default_factory=dict[str, Any])
    #: With ``HANDOVER_FINISH``: what ``RunOptions.resume`` takes elsewhere.
    handover: JsonObject | None = None


class HarnessEngine(Protocol):
    """Engine interface consumed by the persistent harness service."""

    async def run(
        self,
        prompt: str,
        agent: str,
        model: str,
        mode: str,
        opts: RunOptions,
        /,
    ) -> RunResult:
        """Run one agent turn and return its aggregated result.

        Engines name their parameters freely; the harness passes them in
        this order.
        """
        ...
