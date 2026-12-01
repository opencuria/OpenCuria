"""Publish conversation-feed invalidations without live run orchestration.

Apps built on the harness react to a read conversation by connecting a
receiver to ``conversation_read`` from their ``AppConfig.ready()``.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from asgiref.sync import async_to_sync
from django.dispatch import Signal

from common import realtime

from ..models import HarnessSession

FRONTEND_EVENT_CONVERSATIONS_CHANGED = "harness.conversations_changed"

conversation_read = Signal()
"""Sent with ``session_id`` after the user read a root conversation.

Receivers are synchronous, may use the ORM, and must be idempotent. A failing
receiver never undoes the read.
"""

EmitFn = Callable[[str, dict[str, Any], str], Awaitable[None]]

log = structlog.get_logger(__name__)


class ConversationEvents:
    """Notify workspace subscribers when saved conversation state changes."""

    def __init__(self, *, emit: EmitFn | None = None) -> None:
        """Use frontend fan-out by default, or an injected event publisher."""
        self._emit = emit

    async def emit(self, workspace_id: uuid.UUID | str) -> None:
        """Publish one best-effort invalidation to the affected workspace."""
        workspace = str(workspace_id)
        data = {"workspace_id": workspace}
        try:
            if self._emit is not None:
                await self._emit(FRONTEND_EVENT_CONVERSATIONS_CHANGED, data, workspace)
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
        results = conversation_read.send_robust(
            sender=HarnessSession, session_id=session_id
        )
        for receiver, result in results:
            if isinstance(result, Exception):
                log.error(
                    "conversation_read_receiver_failed",
                    session_id=str(session_id),
                    receiver=getattr(receiver, "__qualname__", repr(receiver)),
                    exc_info=result,
                )
