"""Map harness rows, settings and engine models to their response schemas.

Pure mapping for the REST and MCP adapters: no business rules, no ORM queries.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from apps.harness.browser.local_logins import TestLoginFile
from apps.harness.engines.schemas import EngineModelOut
from apps.harness.models.sessions import HarnessSessionMode, HarnessSessionStatus
from apps.harness.part_display import (
    TIMELINE_TEXT_PART_TYPES,
    TimelineMessageRow,
    project_question_definitions,
    timeline_part_payload,
)
from apps.harness.schemas import (
    ComputerUseConfigOut,
    HarnessMessageOut,
    HarnessPartOut,
    HarnessSessionOut,
    ProviderConfigOut,
    TestLoginFileOut,
    TestLoginOut,
)
from apps.harness.sessions.conversations import NO_ATTENTION, SessionAttention
from common.generated import realtime_frontend as frontend_events

if TYPE_CHECKING:
    from apps.harness.agent_settings.service import ComputerUseSettings
    from apps.harness.contracts.steering import SteerEntry
    from apps.harness.interactions.service import PendingInteractions
    from apps.harness.models.provider_accounts import ProviderConfig
    from apps.harness.models.sessions import HarnessPart, HarnessSession
    from apps.harness.providers.models_catalog import ProviderModel
    from apps.harness.sessions.conversations import ConversationService


class PendingInteractionsReader(Protocol):
    """Reads a session tree's open permission and question gates."""

    def list_pending_interactions(
        self, session_id: uuid.UUID, *, include_descendants: bool = False
    ) -> PendingInteractions:
        """Return the pending gates of *session_id* (and its descendants)."""
        ...


@dataclass(frozen=True)
class TimelineSources:
    """Live state a timeline shows besides the saved history."""

    interactions: PendingInteractionsReader
    pending_steers: Callable[[uuid.UUID], list[SteerEntry]]
    scheduled_messages: (
        Callable[[uuid.UUID], Sequence[frontend_events.HarnessScheduledMessage]] | None
    ) = None


@dataclass(frozen=True)
class TimelineBounds:
    """Message-position window: newest *limit* of [since, before)."""

    limit: int | None = None
    before: int | None = None
    since: int | None = None


# ---------------------------------------------------------------------------
# Mappers
# ---------------------------------------------------------------------------


def provider_config_to_out(config: ProviderConfig | None) -> ProviderConfigOut:
    """Map stored model/effort defaults (empty when unconfigured) to the response."""
    if config is None:
        return ProviderConfigOut()
    return ProviderConfigOut(
        **{name: getattr(config, name) or "" for name in ProviderConfigOut.model_fields}
    )


def computer_use_config_to_out(row: ComputerUseSettings) -> ComputerUseConfigOut:
    """Map effective computer-use values to their public schema."""
    return ComputerUseConfigOut(**row)


def session_to_out(
    session: HarnessSession,
    *,
    unread: bool = False,
    manual_unread: bool = False,
    attention: SessionAttention | None = None,
) -> HarnessSessionOut:
    """Map a HarnessSession ORM row to HarnessSessionOut."""
    gate = attention or NO_ATTENTION
    return HarnessSessionOut(
        id=session.id,
        workspace_id=session.workspace_id,
        parent_id=session.parent_id,
        harness_id=getattr(session, "harness_id", "native"),
        title=session.title or "",
        summary=session.summary or "",
        mode=HarnessSessionMode(session.mode),
        agent_name=session.agent_name,
        model=session.model or "",
        reasoning_effort=session.reasoning_effort or "",
        status=HarnessSessionStatus(session.status),
        cost=float(session.cost or 0.0),
        tokens=dict(session.tokens or {}),
        skill_ids=[str(skill_id) for skill_id in (session.skill_ids or [])],
        unread=unread,
        manual_unread=manual_unread,
        needs_attention=gate.needs_attention,
        attention_kind=gate.attention_kind,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


def session_to_out_with_unread(
    conversations: ConversationService, session: HarnessSession
) -> HarnessSessionOut:
    """Map a session and compute its unread and attention flags."""
    return session_to_out(
        session,
        unread=conversations.is_session_unread(session),
        manual_unread=session.manual_unread_at is not None,
        attention=conversations.attention_for_sessions([session]).get(session.id),
    )


def _message_out(message: TimelineMessageRow) -> dict[str, Any]:
    return HarnessMessageOut(
        id=message.id,
        harness_id=message.harness_id or "native",
        role=message.role,
        # Assistant text comes exclusively from ordered text parts.
        content=message.timeline_content or "",
        model=message.model or "",
        reasoning_effort=message.reasoning_effort or "",
        cost=float(message.cost or 0.0),
        tokens=dict(message.tokens or {}),
        finish=message.finish or "",
        error=message.error or "",
        skill_ids=[str(skill_id) for skill_id in (message.skill_ids or [])],
        notice_dismissed_at=message.notice_dismissed_at,
        position=int(message.position or 0),
        message_position=int(message.position or 0),
        created_at=message.created_at,
        completed_at=message.completed_at,
    ).model_dump(mode="json")


def timeline_to_out(
    conversations: ConversationService,
    session: HarnessSession,
    sources: TimelineSources,
    bounds: TimelineBounds | None = None,
) -> dict[str, Any]:
    """Present saved history with explicit interaction and live steering ports.

    Without bounds every message is returned. *limit* keeps the newest messages
    of the range from *since* (inclusive) to *before* (exclusive, message
    positions); ``older_count`` is how many messages precede the returned ones.
    """
    window = bounds or TimelineBounds()
    messages, parts, older_count = conversations.read_timeline(
        session.id, limit=window.limit, before=window.before, since=window.since
    )
    message_positions = {str(message.id): message.position for message in messages}
    parts_by_message: dict[str, list[dict[str, Any]]] = {}
    for part in parts:
        part.message_position = message_positions.get(str(part.message_id), 0)
        payload = timeline_part_payload(
            part,
            text_output=part.timeline_output
            if part.type in TIMELINE_TEXT_PART_TYPES
            else None,
        )
        parts_by_message.setdefault(str(part.message_id), []).append(payload)
    pending = sources.interactions.list_pending_interactions(
        session.id, include_descendants=True
    )
    pending_questions = [
        {
            **question,
            "questions": project_question_definitions(question.get("questions")),
        }
        for question in pending.questions
    ]
    return {
        "session": session_to_out_with_unread(conversations, session).model_dump(
            mode="json"
        ),
        "messages": [
            {
                **_message_out(message),
                "parts": parts_by_message.get(str(message.id), []),
            }
            for message in messages
        ],
        "permissions": pending.permissions,
        "questions": pending_questions,
        "steers": [entry.to_payload() for entry in sources.pending_steers(session.id)],
        "scheduled_messages": (
            sources.scheduled_messages(session.id) if sources.scheduled_messages else []
        ),
        "older_count": older_count,
        "todos": conversations.todo_rows(session.id),
    }


def part_to_out(part: HarnessPart) -> dict[str, Any]:
    """Map expanded part detail, excluding private patch and reasoning fields."""
    safe_meta = dict(part.meta or {})
    if part.type == "patch":
        safe_meta.pop("old_content", None)
        safe_meta.pop("new_content", None)
    display = dict(part.display or {})
    display.pop("_reasoning_line", None)
    return {
        **HarnessPartOut(
            id=part.id,
            message_id=part.message_id,
            type=part.type,
            state=part.state,
            call_id=part.call_id or "",
            title=part.title or "",
            output=part.output or "",
            input=dict(part.input or {}),
            meta=safe_meta,
            position=int(getattr(part, "position", 0) or 0),
            message_position=int(getattr(part, "message_position", 0) or 0),
        ).model_dump(mode="json"),
        "display": display,
        "detail_loaded": True,
    }


def engine_model_to_out(model: ProviderModel) -> EngineModelOut:
    """Convert the shared provider-model shape into this engine's API schema."""
    return EngineModelOut(
        id=model.id,
        name=model.name,
        provider=model.provider,
        reasoning_efforts=list(model.reasoning_efforts),
        default_effort=model.default_effort,
        supports_tools=model.supports_tools,
        context_length=model.context_length,
        max_output_tokens=model.max_output_tokens,
    )


def login_files_out(files: Sequence[TestLoginFile]) -> list[TestLoginFileOut]:
    """Map test-login files (with their skipped entries) to their schemas."""
    return [
        TestLoginFileOut(
            path=file.path,
            logins=[
                TestLoginOut(
                    name=login.name,
                    origin=login.origin,
                    username=login.username,
                    password=login.password,
                    note=login.note,
                )
                for login in file.logins
            ],
            errors=list(file.errors),
        )
        for file in files
    ]
