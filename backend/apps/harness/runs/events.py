"""Run lifecycle events the harness publishes to the apps built on it.

The harness is a core context and never imports its consumers. Apps that
react to run outcomes (for example scheduled-task history) connect a
receiver from their ``AppConfig.ready()``, so dependencies point one way.
"""

from __future__ import annotations

import uuid
from typing import Any, TypedDict, Unpack

import structlog
from django.dispatch import Signal

from apps.harness.models.sessions import HarnessMessage, HarnessSession
from common.generated import realtime_frontend as frontend_events

log = structlog.get_logger(__name__)

FRONTEND_EVENT_STATUS = frontend_events.HARNESS_SESSION_STATUS

assistant_run_finished = Signal()
"""Sent with ``message_id`` once an assistant run has settled.

Receivers are synchronous, may use the ORM, and must be idempotent.
Delivery is best effort: consumers keep their own repair path.
"""

session_activity_changed = Signal()
"""Low-frequency session status, gate and to-do events, independent of clients."""


async def publish_session_activity(event: str, data: dict[str, Any]) -> None:
    """Publish lifecycle changes without putting consumers on the token hot path."""
    if event not in {
        FRONTEND_EVENT_STATUS,
        frontend_events.HARNESS_PERMISSION_REQUIRED,
        frontend_events.HARNESS_QUESTION_REQUIRED,
        frontend_events.HARNESS_TODO_UPDATED,
    }:
        return
    results = await session_activity_changed.asend_robust(
        sender=HarnessMessage, event=event, data=data
    )
    for receiver, result in results:
        if isinstance(result, Exception):
            log.error(
                "session_activity_receiver_failed",
                session_id=data.get("session_id"),
                receiver=getattr(receiver, "__qualname__", repr(receiver)),
            )


async def publish_assistant_run_finished(
    message_id: uuid.UUID, *, session_id: str
) -> None:
    """Notify receivers; a failing receiver never blocks run finalization."""
    results = await assistant_run_finished.asend_robust(
        sender=HarnessMessage, message_id=message_id
    )
    for receiver, result in results:
        if isinstance(result, Exception):
            log.error(
                "assistant_run_finished_receiver_failed",
                session_id=session_id,
                receiver=getattr(receiver, "__qualname__", repr(receiver)),
                exc_info=result,
                secret_safe=True,
            )


class StatusIdentity(TypedDict, total=False):
    """The turn a status belongs to; missing ids come from the run context."""

    #: Model of the turn; absent: the session's model.
    model: str
    #: Assistant message id; absent: the context's message_id.
    assistant_id: str
    #: User message id; absent: the context's user_message_id.
    user_message_id: str
    #: The run context the missing ids come from; absent or None: {}.
    context: dict[str, Any] | None


def session_status_payload(
    session: HarnessSession, status: str, **identity: Unpack[StatusIdentity]
) -> dict[str, Any]:
    """Shape a ``harness.session_status`` payload.

    Missing message ids fall back to the run *context* so a fresh turn is never
    attached to an older answer.
    """
    context = identity.get("context") or {}
    assistant_id = identity.get("assistant_id") or str(
        context.get("message_id", "") or ""
    )
    user_message_id = identity.get("user_message_id") or str(
        context.get("user_message_id", "") or ""
    )
    payload: dict[str, Any] = {
        "workspace_id": str(session.workspace_id),
        "session_id": str(session.id),
        "status": status,
        "model": (identity.get("model") or session.model or "").strip(),
        "reasoning_effort": session.reasoning_effort or "",
    }
    if assistant_id:
        payload["message_id"] = assistant_id
    if user_message_id:
        payload["user_message_id"] = user_message_id
    return payload
