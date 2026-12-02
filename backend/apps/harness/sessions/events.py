"""Publish conversation-feed invalidations without live run orchestration.

Apps built on the harness react to a read or deleted conversation by
connecting a receiver to ``conversation_read`` or ``conversation_deleted``
from their ``AppConfig.ready()``.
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
            log.warning(
                "harness_frontend_emit_failed",
                event_name=FRONTEND_EVENT_CONVERSATIONS_CHANGED,
            )

    def emit_sync(self, workspace_id: uuid.UUID | str) -> None:
        """Bridge sync views/worker threads, or schedule on the caller's loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            async_to_sync(self.emit)(workspace_id)
        else:
            loop.create_task(self.emit(workspace_id))

    def read(self, session_id: uuid.UUID) -> None:
        """Tell the apps built on the harness that a root conversation was read."""
        self._send("conversation_read", conversation_read, session_id=session_id)

    def deleted(
        self, session_id: uuid.UUID, *, organization_id: uuid.UUID, owner_id: int
    ) -> None:
        """Tell the apps built on the harness that a root conversation is gone."""
        self._send(
            "conversation_deleted",
            conversation_deleted,
            session_id=session_id,
            organization_id=organization_id,
            owner_id=owner_id,
        )

    @staticmethod
    def _send(name: str, signal: Signal, *, session_id: uuid.UUID, **data: Any) -> None:
        """Run every receiver of *signal*; log the ones that fail and carry on."""
        results = signal.send_robust(
            sender=HarnessSession, session_id=session_id, **data
        )
        for receiver, result in results:
            if isinstance(result, Exception):
                log.error(
                    f"{name}_receiver_failed",
                    session_id=str(session_id),
                    receiver=getattr(receiver, "__qualname__", repr(receiver)),
                    exc_info=result,
                )
