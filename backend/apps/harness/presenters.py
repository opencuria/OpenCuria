"""Map harness rows, settings and engine models to their response schemas.

Pure mapping for the REST and MCP adapters: no business rules, no ORM queries.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from apps.harness.engines.schemas import EngineModelOut
from apps.harness.part_display import (
    TIMELINE_TEXT_PART_TYPES,
    project_question_definitions,
    timeline_part_payload,
)
from apps.harness.schemas import (
    ComputerUseConfigOut,
    HarnessMessageOut,
    HarnessPartOut,
    HarnessSessionOut,
    ProviderConfigOut,
)

if TYPE_CHECKING:
    from apps.harness.contracts.steering import SteerEntry
    from apps.harness.interactions.service import InteractionService
    from apps.harness.models.sessions import HarnessPart, HarnessSession
    from apps.harness.sessions.conversations import ConversationService


# ---------------------------------------------------------------------------
# Mappers
# ---------------------------------------------------------------------------


def provider_config_to_out(config) -> ProviderConfigOut:  # type: ignore[no-untyped-def]
    """Map stored model/effort defaults (empty when unconfigured) to the response."""
    if config is None:
        return ProviderConfigOut()
    return ProviderConfigOut(
        **{name: getattr(config, name) or "" for name in ProviderConfigOut.model_fields}
    )


def computer_use_config_to_out(row: dict) -> ComputerUseConfigOut:
    """Map effective computer-use values to their public schema."""
    return ComputerUseConfigOut(**row)


def session_to_out(
    session,
    *,
    unread: bool = False,
    manual_unread: bool = False,
    needs_attention: bool = False,
    attention_kind: str = "",
) -> HarnessSessionOut:  # type: ignore[no-untyped-def]
    """Map a HarnessSession ORM row to HarnessSessionOut."""
    return HarnessSessionOut(
        id=session.id,
        workspace_id=session.workspace_id,
        parent_id=session.parent_id,
        harness_id=getattr(session, "harness_id", "native"),
        title=session.title or "",
        summary=session.summary or "",
        mode=session.mode,
        agent_name=session.agent_name,
        model=session.model or "",
        reasoning_effort=session.reasoning_effort or "",
        status=session.status,
        cost=float(session.cost or 0.0),
        tokens=dict(session.tokens or {}),
        skill_ids=[str(skill_id) for skill_id in (session.skill_ids or [])],
        unread=unread,
        manual_unread=manual_unread,
        needs_attention=needs_attention,
        attention_kind=attention_kind,
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


def session_to_out_with_unread(
    conversations: ConversationService, session: HarnessSession
) -> HarnessSessionOut:
    """Map a session and compute its unread and attention flags."""
    attention = conversations.attention_for_sessions([session]).get(session.id, {})
    return session_to_out(
        session,
        unread=conversations.is_session_unread(session),
        manual_unread=session.manual_unread_at is not None,
        needs_attention=attention.get("needs_attention", False),
        attention_kind=attention.get("attention_kind", ""),
    )


def timeline_to_out(
    conversations: ConversationService,
    session: HarnessSession,
    *,
    interactions: InteractionService,
    pending_steers: Callable[[uuid.UUID], list[SteerEntry]],
    scheduled_messages: Callable[[uuid.UUID], list[dict[str, Any]]] | None = None,
    limit: int | None = None,
    before: int | None = None,
    since: int | None = None,
) -> dict[str, Any]:
    """Present saved history with explicit interaction and live steering ports.

    Without bounds every message is returned. *limit* keeps the newest messages
    of the range from *since* (inclusive) to *before* (exclusive, message
    positions); ``older_count`` is how many messages precede the returned ones.
    """
    messages, parts, older_count = conversations.read_timeline(
        session.id, limit=limit, before=before, since=since
    )
    message_positions = {
        str(message.id): int(getattr(message, "position", 0) or 0)
        for message in messages
    }
    parts_by_message: dict[str, list] = {}
    for part in parts:
        part.message_position = message_positions.get(str(part.message_id), 0)
        payload = timeline_part_payload(
            part,
            text_output=getattr(part, "timeline_output", "")
            if part.type in TIMELINE_TEXT_PART_TYPES
            else None,
        )
        parts_by_message.setdefault(str(part.message_id), []).append(payload)
    pending = interactions.list_pending_interactions(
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
                **HarnessMessageOut(
                    id=message.id,
                    harness_id=getattr(message, "harness_id", "native"),
                    role=message.role,
                    # Assistant text comes exclusively from ordered text parts.
                    content=getattr(message, "timeline_content", "") or "",
                    model=message.model or "",
                    reasoning_effort=message.reasoning_effort or "",
                    cost=float(message.cost or 0.0),
                    tokens=dict(message.tokens or {}),
                    finish=message.finish or "",
                    error=message.error or "",
                    skill_ids=[str(skill_id) for skill_id in (message.skill_ids or [])],
                    notice_dismissed_at=message.notice_dismissed_at,
                    position=int(getattr(message, "position", 0) or 0),
                    message_position=int(getattr(message, "position", 0) or 0),
                    created_at=message.created_at,
                    completed_at=message.completed_at,
                ).model_dump(mode="json"),
                "parts": parts_by_message.get(str(message.id), []),
            }
            for message in messages
        ],
        "permissions": pending.permissions,
        "questions": pending_questions,
        "steers": [entry.to_payload() for entry in pending_steers(session.id)],
        "scheduled_messages": (
            scheduled_messages(session.id) if scheduled_messages else []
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


def engine_model_to_out(model) -> EngineModelOut:  # type: ignore[no-untyped-def]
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
