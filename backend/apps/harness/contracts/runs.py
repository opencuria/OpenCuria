"""Parameter objects of session creation, run admission and message edits.

The REST and MCP adapters, the durable command facade, the execution service
and run admission all take these objects, so a new option is declared once
with its default. Durable commands carry :class:`StartRunOptions` and
:class:`EditOptions` as JSON to an execution worker, maybe of another release:
pydantic rebuilds them there and ignores options that release does not know.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StartRunOptions:
    """How one run is admitted besides its session and prompt."""

    #: Organization whose providers and skills apply (None: the session's).
    organization_id: uuid.UUID | None = None
    #: Workspace of the run ("": the session's).
    workspace_id: str = ""
    #: Who starts the run (skills, provider accounts); None for system runs.
    user_id: int | None = None
    #: Skills selected for this prompt only.
    skill_ids: list[str] = field(default_factory=list[str])
    #: A scheduled launch: needs an idle running workspace.
    scheduled: bool = False
    #: Provider accounts per provider; None resolves the user's defaults.
    account_ids: dict[str, str] | None = None
    #: Subagent depth limit; None uses the organization's setting.
    max_depth: int | None = None
    #: The edited user message an edit rerun replaces (set by message edits).
    edit_message_id: uuid.UUID | None = None
    #: The sending clients' own ids of the messages the prompt holds.
    client_message_ids: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class EditOptions:
    """Run options of a user-message edit; ``None`` keeps the session's choice."""

    mode: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    #: Skills of the edited message; None keeps the ones it was sent with.
    skill_ids: list[str] | None = None
    #: Organization of the rerun (None: the session's).
    organization_id: uuid.UUID | None = None
    #: Workspace of the rerun ("": the session's).
    workspace_id: str = ""
    #: Who edits (ownership of external conversations, skills).
    user_id: int | None = None
    #: The editing client's own id of the message, as in a start.
    client_message_ids: list[str] = field(default_factory=list[str])


@dataclass(frozen=True)
class ProviderCheck:
    """Whose provider accounts a pre-run provider check resolves against."""

    user_id: int | None = None
    #: Provider accounts per provider; None resolves the user's defaults.
    account_ids: dict[str, str] | None = None


@dataclass(frozen=True)
class NewSession:
    """A session to create; its prompt is persisted when its first run starts."""

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    prompt: str
    agent_name: str = "build"
    mode: str = "build"
    #: Model reference; "" lets the agent configuration choose (Auto).
    model: str = ""
    reasoning_effort: str = ""
    #: "" derives the title from the prompt.
    title: str = ""
    #: Parent of a subagent session (scope and engine are inherited).
    parent_id: uuid.UUID | None = None
    #: Creator; None for system sessions.
    user_id: int | None = None
    #: Engine id ("native", "claude", "codex").
    harness_id: str = "native"
    #: Claude engine: the provider account to use (None: the selected one).
    connection_id: uuid.UUID | str | None = None
    #: Id the caller derives itself, so that a repeat finds the session.
    id: uuid.UUID | None = None


#: The parameter objects of callers that pass no options (frozen, shared).
DEFAULT_START_RUN_OPTIONS = StartRunOptions()
DEFAULT_EDIT_OPTIONS = EditOptions()
DEFAULT_PROVIDER_CHECK = ProviderCheck()
