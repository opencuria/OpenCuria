"""Publish conversation-feed invalidations without live run orchestration.

Apps built on the harness react to a read, renamed or deleted conversation by
connecting a receiver to ``conversation_read``, ``conversation_renamed`` or
``conversation_deleted`` from their ``AppConfig.ready()``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from asgiref.sync import async_to_sync
from django.dispatch import Signal

from apps.harness.models.sessions import HarnessSession
from common import realtime
from common.generated import realtime_frontend as frontend_events

FRONTEND_EVENT_CONVERSATIONS_CHANGED = frontend_events.HARNESS_CONVERSATIONS_CHANGED

conversation_read = Signal()
"""Sent with ``session_id`` after the user read a root conversation.

Receivers are synchronous, may use the ORM, and must be idempotent. A failing
receiver never undoes the read.
"""

conversation_renamed = Signal()
"""Sent with ``session_id`` after a root conversation got another title.

Like ``conversation_read``: synchronous, idempotent receivers whose failure
never undoes the change.
"""

conversation_deleted = Signal()
"""Sent with ``session_id``, ``organization_id`` and ``owner_id`` (the
workspace owner) after a root conversation was deleted.

Like ``conversation_read``: synchronous, idempotent receivers whose failure
never undoes the deletion.
"""

EmitFn = Callable[
    [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
]

log = structlog.get_logger(__name__)

#: Invalidations scheduled from synchronous code on a running loop.
_pending_emits: set[asyncio.Task[None]] = set()


class ConversationEvents:
    """Notify workspace subscribers when saved conversation state changes."""

    def __init__(self, *, emit: EmitFn | None = None) -> None:
        """Use frontend fan-out by default, or an injected event publisher."""
        self._emit = emit

    async def emit(self, workspace_id: uuid.UUID | str) -> None:
        """Publish one best-effort invalidation to the affected workspace."""
        workspace = str(workspace_id)
        data: frontend_events.HarnessConversationsChanged = {"workspace_id": workspace}
        try:
            if self._emit is not None:
                await self._emit(
                    FRONTEND_EVENT_CONVERSATIONS_CHANGED, dict(data), workspace
                )
            else:
                await realtime.emit_to_frontend(
                    FRONTEND_EVENT_CONVERSATIONS_CHANGED, data, workspace
                )
        except Exception:
            # Best-effort fan-out boundary: a failed invalidation never fails
            # the conversation change that caused it.
            log.warning(
                "harness_frontend_emit_failed",
                event_name=FRONTEND_EVENT_CONVERSATIONS_CHANGED,
                exc_info=True,
                secret_safe=True,
            )

    def emit_sync(self, workspace_id: uuid.UUID | str) -> None:
        """Bridge sync views/worker threads, or schedule on the caller's loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            async_to_sync(self.emit)(workspace_id)
        else:
            task = loop.create_task(self.emit(workspace_id))
            # Keep a reference until done; the loop holds only a weak one.
            _pending_emits.add(task)
            task.add_done_callback(_pending_emits.discard)

    def read(self, session_id: uuid.UUID) -> None:
        """Tell the apps built on the harness that a root conversation was read."""
        self._send(
            conversation_read,
            "conversation_read_receiver_failed",
            session_id=session_id,
        )

    def renamed(self, session_id: uuid.UUID) -> None:
        """Tell the apps built on the harness that a root got another title."""
        self._send(
            conversation_renamed,
            "conversation_renamed_receiver_failed",
            session_id=session_id,
        )

    def deleted(
        self, session_id: uuid.UUID, *, organization_id: uuid.UUID, recipient_id: int
    ) -> None:
        """Tell the apps built on the harness that a root conversation is gone.

        *recipient_id* is the member who heard about it (``chat_recipient``).
        """
        self._send(
            conversation_deleted,
            "conversation_deleted_receiver_failed",
            session_id=session_id,
            organization_id=organization_id,
            recipient_id=recipient_id,
        )

    @staticmethod
    def _send(
        signal: Signal, failure_event: str, *, session_id: uuid.UUID, **data: object
    ) -> None:
        """Run every receiver of *signal*; log the ones that fail and carry on."""
        results = signal.send_robust(
            sender=HarnessSession, session_id=session_id, **data
        )
        for receiver, result in results:
            if isinstance(result, Exception):
                log.error(
                    failure_event,
                    session_id=str(session_id),
                    receiver=getattr(receiver, "__qualname__", repr(receiver)),
                    exc_info=result,
                    secret_safe=True,
                )
