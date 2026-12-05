"""Keyword options of run admission and message edits.

The REST and MCP adapters, the durable command facade, the execution service
and run admission all take these options, so a new option is declared once.
"""

from __future__ import annotations

import uuid
from typing import NotRequired, TypedDict


class StartRunOptions(TypedDict, total=False):
    """How one run is admitted besides its session and prompt."""

    organization_id: uuid.UUID | None
    workspace_id: str
    user_id: int | None
    skill_ids: list[str] | None
    scheduled: bool
    account_ids: dict[str, str] | None
    max_depth: int | None
    #: The edited user message an edit rerun replaces (set by message edits).
    edit_message_id: uuid.UUID | None


class EditOptions(TypedDict, total=False):
    """Run options of a user-message edit; ``None`` keeps the session's choice."""

    mode: str | None
    model: str | None
    reasoning_effort: str | None
    skill_ids: list[str] | None
    organization_id: uuid.UUID | None
    workspace_id: str
    user_id: int | None


class ProviderCheckOptions(TypedDict, total=False):
    """Whose provider accounts a pre-run provider check resolves against."""

    user_id: int | None
    account_ids: dict[str, str] | None


class NewSessionRequest(TypedDict):
    """A session to create; its prompt is persisted when its first run starts."""

    workspace_id: uuid.UUID
    organization_id: uuid.UUID
    prompt: str
    agent_name: NotRequired[str]
    mode: NotRequired[str]
    model: NotRequired[str]
    reasoning_effort: NotRequired[str]
    title: NotRequired[str]
    parent_id: NotRequired[uuid.UUID | None]
    skill_ids: NotRequired[list[str] | None]
    user_id: NotRequired[int | None]
    harness_id: NotRequired[str]
    connection_id: NotRequired[uuid.UUID | str | None]
