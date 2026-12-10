"""System-prompt composer for the agent harness.

Assembles the system prompt from the agent definition, shared OpenCuria
product context, project context files (``AGENTS.md`` walk-up with ``CLAUDE.md``
fallback), environment facts (date, platform, working directory, mode), the
available tools, and the subagent descriptions used by the ``task`` tool.

Truncation limits (documented here so callers can reason about them):

- ``MAX_CONTEXT_FILES`` (3): at most this many context files are
  inlined, nearest-first.
- ``MAX_CONTEXT_FILE_BYTES`` (32 KiB): per-file read cap passed to the
  accessor (files above it are skipped, not partially inlined).
- ``MAX_CONTEXT_TOTAL_CHARS`` (64 KiB): total inlined context budget;
  the walk stops once the budget is exhausted.

Selected skills are rendered as a section only when non-empty; no loading
logic lives here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import structlog

from apps.harness.access.base import ACCESSOR_FAILURES, HARNESS_WORKSPACE_ROOT
from apps.harness.access.guest import guest_of
from apps.harness.agents.definitions import AgentDefinition

from .opencuria import opencuria_context

if TYPE_CHECKING:
    from apps.harness.access.base import WorkspaceAccessor
    from apps.harness.providers.base import ToolSchema

log = structlog.get_logger(__name__)

#: Max number of context files inlined into the system prompt.
MAX_CONTEXT_FILES = 3

#: Per-file read cap for context files (bytes).
MAX_CONTEXT_FILE_BYTES = 32 * 1024

#: Total inlined context budget (chars).
MAX_CONTEXT_TOTAL_CHARS = 64 * 1024

#: Directories the context walk visits at most (a pathological depth guard).
_MAX_WALK_DEPTH = 32

_CONTEXT_FILENAMES = ("AGENTS.md", "CLAUDE.md")


@dataclass
class LoadedContextFile:
    """One project context file inlined into the system prompt."""

    path: str
    content: str
    truncated: bool = False


@dataclass
class ComposedPrompt:
    """Result of composing a system prompt."""

    system: str
    sources: list[str] = field(default_factory=list[str])
    truncated: bool = False


def _walk_up_directories(cwd: str) -> list[str]:
    """Return *cwd* and each ancestor down to the workspace root."""
    normalized = (cwd or HARNESS_WORKSPACE_ROOT).rstrip("/") or "/"
    if not normalized.startswith("/"):
        normalized = f"{HARNESS_WORKSPACE_ROOT}/{normalized}"
    chain: list[str] = [normalized]
    while normalized not in ("", "/") and normalized != HARNESS_WORKSPACE_ROOT:
        parent = normalized.rsplit("/", 1)[0] or "/"
        chain.append(parent)
        normalized = parent
        if len(chain) > _MAX_WALK_DEPTH:
            break
    if HARNESS_WORKSPACE_ROOT not in chain:
        chain.append(HARNESS_WORKSPACE_ROOT)
    return chain


async def load_project_context(
    accessor: WorkspaceAccessor | None,
    cwd: str,
) -> tuple[list[LoadedContextFile], bool]:
    """Walk up from *cwd*, loading ``AGENTS.md`` (fallback ``CLAUDE.md``).

    At each directory (nearest first) ``AGENTS.md`` is tried before
    ``CLAUDE.md``; the first hit per directory level wins and the walk
    stops after :data:`MAX_CONTEXT_FILES` files or when the total char
    budget is exhausted. Accessor failures (missing files, runner errors,
    oversized files) are skipped per file and logged — a broken context
    file must never break the run.

    Returns:
        A ``(files, truncated)`` pair; ``truncated`` is True when a
        limit or an error cut the context short.
    """
    if accessor is None:
        return [], False
    walk = _ContextWalk()
    for directory in _walk_up_directories(cwd):
        if len(walk.found) >= MAX_CONTEXT_FILES:
            walk.truncated = True
            break
        if await walk.load_directory(accessor, directory) == _STOP:
            break
    return walk.found, walk.truncated


_NEXT, _FOUND, _STOP = "next", "found", "stop"


@dataclass
class _ContextWalk:
    """Files and budget of one context walk."""

    found: list[LoadedContextFile] = field(default_factory=list[LoadedContextFile])
    truncated: bool = False
    total_chars: int = 0

    async def load_directory(self, accessor: WorkspaceAccessor, directory: str) -> str:
        """Load the first context file of *directory*; return the walk's next step."""
        for filename in _CONTEXT_FILENAMES:
            outcome = await self._load(accessor, f"{directory.rstrip('/')}/{filename}")
            if outcome != _NEXT:
                return outcome
        return _NEXT

    async def _load(self, accessor: WorkspaceAccessor, candidate: str) -> str:
        try:
            stored = await accessor.read_file(
                candidate, max_size=MAX_CONTEXT_FILE_BYTES
            )
        except ACCESSOR_FAILURES as exc:
            log.debug(
                "context_file_unreadable",
                path=candidate,
                error_type=type(exc).__name__,
            )
            return _NEXT
        if stored.truncated:
            log.debug("context_file_too_large", path=candidate)
            self.truncated = True
            return _NEXT
        try:
            text = stored.content.decode("utf-8")
        except UnicodeDecodeError:
            log.debug("context_file_not_utf8", path=candidate)
            return _NEXT
        if self.total_chars + len(text) > MAX_CONTEXT_TOTAL_CHARS:
            log.debug("context_budget_exhausted", path=candidate)
            self.truncated = True
            return _STOP
        self.found.append(LoadedContextFile(path=candidate, content=text))
        self.total_chars += len(text)
        return _FOUND


@dataclass(frozen=True)
class PromptInputs:
    """What one run's system prompt is composed from.

    Attributes:
        agent: Static agent definition (prompt + permissions).
        mode: Active mode (``plan`` or ``build``).
        tools: Filtered tool schemas offered to the model.
        subagents: Name -> description for the ``task`` tool.
        accessor: Workspace accessor for the ``AGENTS.md`` walk-up
            (None skips project context); its guest OS shapes the
            environment text.
        cwd: Working directory the walk-up starts from.
        now: Timestamp for the environment section (defaults to UTC).
        skills: SKILL.md documents the user selected; appended in full.
        skill_catalog: ``(name, description)`` of the loadable plugin
            skills; only these lines enter the prompt (progressive
            disclosure through the ``skill`` tool).
        native_tool_contracts: The CLI owns native tool names and descriptions.
    """

    agent: AgentDefinition
    mode: str
    tools: list[ToolSchema] | None = None
    subagents: dict[str, str] | None = None
    accessor: WorkspaceAccessor | None = None
    cwd: str = HARNESS_WORKSPACE_ROOT
    now: datetime | None = None
    skills: list[str] | None = None
    native_tool_contracts: bool = False
    skill_catalog: list[tuple[str, str]] | None = None


#: Local tool names and the CLI's native names they become.
_NATIVE_TOOL_NAMES = (
    ("read", "Read"),
    ("glob", "Glob"),
    ("grep", "Grep"),
    ("bash", "Bash"),
)

#: Agent-prompt phrases rewritten for CLIs that own their tool contracts.
_NATIVE_PHRASES = (
    ("Read, Glob, Grep, list", "Read, Glob, Grep"),
    ("read tools (Read, Glob, Grep, list)", "Read, Glob, and Grep"),
    ("question tool", "mcp__opencuria__question tool"),
)


def _native_agent_prompt(prompt: str) -> str:
    """Adapt tool names only; never replace the CLI's native tool contracts."""
    for local, native in _NATIVE_TOOL_NAMES:
        prompt = re.sub(rf"\b{local}\b", native, prompt)
    for phrase, native in _NATIVE_PHRASES:
        prompt = prompt.replace(phrase, native)
    return prompt


def _project_section(files: list[LoadedContextFile]) -> str:
    lines = ["# Project context"]
    lines.extend(f"## {loaded.path}\n{loaded.content.strip()}" for loaded in files)
    return "\n\n".join(lines)


def _plan_reminder(agent: AgentDefinition) -> str:
    """Return what plan mode means for *agent*."""
    if agent.name == "explore":
        return (
            "Plan mode does not relax Explore's read-only restrictions. "
            "Do not edit files, run tests or mutating commands, or delegate."
        )
    reminder = (
        "Plan mode: research, tests, builds, and development servers may "
        "create ordinary temporary artifacts. "
    )
    if agent.name == "plan":
        reminder += "Ask before deliberate source/configuration changes. "
    return (
        reminder + "Shell commands, background processes, and delegated tools "
        "follow the configured agent permissions."
    )


def _environment_section(inputs: PromptInputs, platform: str, moment: datetime) -> str:
    lines = [
        "# Environment",
        f"Date: {moment.strftime('%Y-%m-%d')}",
        f"Platform: {platform}",
        f"Working directory: {inputs.cwd}",
        (
            f"Mode: {inputs.mode} (plan = scope and propose; "
            "build = implement intended changes directly)"
        ),
    ]
    if inputs.mode == "plan":
        lines.append(_plan_reminder(inputs.agent))
    return "\n".join(lines)


def _tools_section(tools: list[ToolSchema], *, native_tool_contracts: bool) -> str:
    lines = ["# OpenCuria tools" if native_tool_contracts else "# Available tools"]
    lines.extend(f"- {schema.name}: {schema.description}" for schema in tools)
    if not native_tool_contracts:
        lines.append(
            "Independent tool calls in one assistant message run in parallel. "
            "Issue multiple tool calls in a single step for independent work; "
            "wait for results before dependent follow-ups."
        )
    return "\n".join(lines)


def _subagents_section(subagents: dict[str, str]) -> str:
    return "\n".join(
        [
            "# Subagents (via the task tool)",
            *[
                f"- {name}: {description}"
                for name, description in sorted(subagents.items())
            ],
            (
                "Launch independent subagents in one message with multiple task "
                "tool calls so they run in parallel."
            ),
        ]
    )


def _skill_sections(inputs: PromptInputs) -> list[str]:
    sections: list[str] = []
    if inputs.skill_catalog:
        sections.append(render_skill_catalog(inputs.skill_catalog))
    if inputs.skills:
        sections.append(
            "# Selected skills\nThe user selected these skills for this chat; "
            "follow them.\n\n" + "\n\n".join(skill.strip() for skill in inputs.skills)
        )
    return sections


async def compose_system_prompt(inputs: PromptInputs) -> ComposedPrompt:
    """Compose the full system prompt for an agent run.

    Returns:
        The composed prompt plus loaded sources and a truncated flag.
    """
    if inputs.mode not in ("plan", "build"):
        raise ValueError(f"Invalid mode '{inputs.mode}'; expected plan|build")
    agent_prompt = inputs.agent.system_prompt.strip()
    if inputs.native_tool_contracts:
        agent_prompt = _native_agent_prompt(agent_prompt)
    sections: list[str] = [agent_prompt]
    guest = guest_of(inputs.accessor)
    product_context = opencuria_context(inputs.agent, guest)
    if product_context:
        sections.append(product_context)
    files, truncated = await load_project_context(inputs.accessor, inputs.cwd)
    if files:
        sections.append(_project_section(files))
    moment = inputs.now or datetime.now(UTC)
    sections.append(_environment_section(inputs, guest.display_name, moment))
    if inputs.tools:
        sections.append(
            _tools_section(
                inputs.tools, native_tool_contracts=inputs.native_tool_contracts
            )
        )
    if inputs.subagents:
        sections.append(_subagents_section(inputs.subagents))
    sections.extend(_skill_sections(inputs))
    return ComposedPrompt(
        system="\n\n".join(sections),
        sources=[loaded.path for loaded in files],
        truncated=truncated,
    )


def render_skill_catalog(catalog: list[tuple[str, str]]) -> str:
    """Render the loadable skills: names and descriptions only."""
    lines = [
        "# Skills",
        (
            "Skills hold specialized instructions for specific tasks. When a task "
            "matches a skill's description, load it with the skill tool before you "
            "start."
        ),
        "<available_skills>",
        *[f"- {name}: {description}" for name, description in catalog],
        "</available_skills>",
    ]
    return "\n".join(lines)


__all__ = [
    "MAX_CONTEXT_FILES",
    "MAX_CONTEXT_FILE_BYTES",
    "MAX_CONTEXT_TOTAL_CHARS",
    "ComposedPrompt",
    "LoadedContextFile",
    "PromptInputs",
    "compose_system_prompt",
    "load_project_context",
]
