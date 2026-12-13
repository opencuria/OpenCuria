"""Saved conversation history, feeds, forking, unread state and notice dismissal.

REST and MCP share these operations without constructing a live agent harness.
Repositories own persistence; conversation events publish feed invalidations.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Any, Literal, TypedDict, Unpack

import structlog
from asgiref.sync import sync_to_async

from apps.harness.engines.codex.catalog import codex_provider
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessPart,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.part_display import TimelinePartRow
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import (
    HarnessMessageRepository,
    TimelineMessageRow,
)
from apps.harness.repositories.parts import HarnessPartRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.todos.repositories import TodoRepository
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import NotFoundError

from .access import SessionAccessService
from .events import ConversationEvents

log = structlog.get_logger(__name__)


#: Which pending gate a session waits on; empty while nothing is pending.
AttentionKind = Literal["permission", "question", "both", ""]


@dataclass(frozen=True)
class SessionAttention:
    """Whether a session (or a descendant) waits on a pending gate."""

    needs_attention: bool
    attention_kind: AttentionKind

    def as_row(self) -> dict[str, bool | str]:
        """Return the flags as conversation-feed row fields."""
        return {
            "needs_attention": self.needs_attention,
            "attention_kind": self.attention_kind,
        }


NO_ATTENTION = SessionAttention(needs_attention=False, attention_kind="")


def _attention(*, has_permission: bool, has_question: bool) -> SessionAttention:
    kind: AttentionKind = ""
    if has_permission and has_question:
        kind = "both"
    elif has_permission:
        kind = "permission"
    elif has_question:
        kind = "question"
    return SessionAttention(needs_attention=bool(kind), attention_kind=kind)


class ConversationSeams(TypedDict, total=False):
    """Collaborators a conversation service may be given (defaults otherwise)."""

    #: Session repository; absent: HarnessSessionRepository.
    sessions: type[HarnessSessionRepository]
    #: Message repository; absent: HarnessMessageRepository.
    messages: type[HarnessMessageRepository]
    #: Part repository; absent: HarnessPartRepository.
    parts: type[HarnessPartRepository]
    #: Todo repository; absent: TodoRepository.
    todos: type[TodoRepository]
    #: Permission requests; absent: PermissionRequestRepository.
    permission_requests: type[PermissionRequestRepository]
    #: Question requests; absent: QuestionRequestRepository.
    questions: type[QuestionRequestRepository]
    #: Chat list events; absent: ConversationEvents().
    events: ConversationEvents
    #: Workspace fences; absent: WorkspaceAdmissionService().
    workspace_admission: WorkspaceAdmissionService


class ConversationService:
    """Read and update saved conversation state independently of live runs."""

    def __init__(self, **seams: Unpack[ConversationSeams]) -> None:
        """Inject persistence and notifications without depending on execution."""
        self.sessions = seams.get("sessions") or HarnessSessionRepository
        self.messages = seams.get("messages") or HarnessMessageRepository
        self.parts = seams.get("parts") or HarnessPartRepository
        self.todos = seams.get("todos") or TodoRepository
        self.permission_requests = (
            seams.get("permission_requests") or PermissionRequestRepository
        )
        self.questions = seams.get("questions") or QuestionRequestRepository
        self.events = seams.get("events") or ConversationEvents()
        self.workspace_admission = (
            seams.get("workspace_admission") or WorkspaceAdmissionService()
        )

    def get_session(self, session_id: uuid.UUID) -> HarnessSession:
        """Return a saved session or raise NotFoundError."""
        session = self.sessions.get_by_id(session_id)
        if session is None:
            raise NotFoundError("HarnessSession", str(session_id))
        return session

    def root_id(self, session: HarnessSession) -> uuid.UUID:
        """Return the id of the top-level chat *session* belongs to."""
        return self.sessions.get_root_id(session)

    def list_sessions(self, workspace_id: uuid.UUID) -> list[HarnessSession]:
        """Return all sessions of a workspace."""
        return self.sessions.list_for_workspace(workspace_id)

    def read_timeline(
        self,
        session_id: uuid.UUID,
        *,
        limit: int | None = None,
        before: int | None = None,
        since: int | None = None,
    ) -> tuple[list[TimelineMessageRow], list[TimelinePartRow], int]:
        """Return message rows, their lightweight parts and the older-row count.

        The caller has resolved the session. *limit* keeps the newest messages
        of the range from *since* (inclusive) up to *before* (exclusive).
        """
        messages, older_count = self.messages.timeline_window(
            session_id, limit=limit, before=before, since=since
        )
        if not messages:
            return [], [], older_count
        windowed = limit is not None or before is not None or since is not None
        # Positions are unique per session and the window is contiguous, so a
        # position range selects exactly its parts without a huge IN list.
        parts = self.parts.timeline_rows(
            session_id,
            (messages[0].position, messages[-1].position) if windowed else None,
        )
        return messages, parts, older_count

    def get_part(self, session_id: uuid.UUID, part_id: uuid.UUID) -> HarnessPart:
        """Return a full part only when it belongs to the supplied session."""
        self.get_session(session_id)
        part = self.parts.get_for_session(session_id, part_id)
        if part is None:
            raise NotFoundError("HarnessPart", str(part_id))
        return part

    def list_timeline_messages(self, session_id: uuid.UUID) -> list[HarnessMessage]:
        """Return message headers without duplicate assistant text bodies."""
        self.get_session(session_id)
        return self.messages.list_timeline_for_session(session_id)

    async def discard_empty_chat(self, session: HarnessSession) -> None:
        """Delete a just-created chat whose first run was never admitted.

        Deletes here under the admission lock rather than through the
        execution worker, which may be the reason the run was refused. A chat
        that holds messages or was admitted (busy) is kept. Best effort: a
        failed cleanup only logs, so the caller can report the original error.
        """
        try:
            deleted = await sync_to_async(self.discard_unstarted)(
                session.id,
                workspace_id=session.workspace_id,
                organization_id=session.organization_id,
                release=lambda: True,
            )
            if deleted:
                await self.events.emit(session.workspace_id)
        except Exception:
            # Boundary: the caller reports the refusal that triggered cleanup.
            log.warning(
                "empty_chat_cleanup_failed",
                session_id=str(session.id),
                exc_info=True,
                secret_safe=True,
            )

    def list_todos(self, session_id: uuid.UUID) -> list[dict[str, Any]]:
        """Return persisted todos of a session as plain dicts."""
        return self.todo_rows(self.get_session(session_id).id)

    def todo_rows(self, session_id: uuid.UUID) -> list[dict[str, Any]]:
        """Todos of an already resolved session as plain dicts."""
        return [
            {
                "id": str(row.id),
                "content": row.content,
                "status": row.status,
                "priority": row.priority,
                "order": row.order,
            }
            for row in self.todos.list_for_session(session_id)
        ]

    async def fork_session(
        self,
        session_id: uuid.UUID,
        message_id: uuid.UUID | None = None,
    ) -> HarnessSession:
        """Copy a root session through an answer, or its entire history."""
        session = await sync_to_async(self.get_session)(session_id)
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        SessionAccessService.require_user_promptable(session.parent_id)
        # Fork is read-only (no assertNotBusy, like OpenCode): it must
        # also work while the source session has an active run.
        if message_id is not None:
            message = await sync_to_async(self.messages.get_by_id)(message_id)
            if message is None or message.session_id != session.id:
                raise ValueError(f"Message '{message_id}' not in session")
            if message.role != "assistant":
                raise ValueError("Fork message must be an assistant answer")
        title = _forked_title(session.title or "")
        fork_kwargs: dict[str, Any] = {
            "workspace_id": session.workspace_id,
            "organization_id": session.organization_id,
            "title": title,
            "mode": session.mode,
            "agent_name": session.agent_name,
            "model": session.model or "",
            "reasoning_effort": session.reasoning_effort or "",
            "skill_ids": list(session.skill_ids or []),
        }
        if getattr(session, "harness_id", "native") != "native":
            fork_kwargs.update(
                harness_id=session.harness_id,
                created_by_id=getattr(session, "created_by_id", None),
                external_session_id="",
                engine_state=(
                    {"provider_id": codex_provider(session.model, session.engine_state)}
                    if session.harness_id == "codex"
                    else {}
                ),
            )
        forked = await sync_to_async(self.sessions.create_fork)(**fork_kwargs)
        await sync_to_async(self.messages.copy_prefix)(
            session.id, forked.id, message_id
        )
        log.info(
            "harness_session_forked",
            session_id=str(session.id),
            fork_id=str(forked.id),
        )
        await self.events.emit(forked.workspace_id)
        return forked

    def list_conversations(
        self, *, workspace_ids: list[uuid.UUID]
    ) -> list[dict[str, Any]]:
        """List root sessions across owned workspaces (conversations feed)."""
        sessions = self.sessions.list_for_workspaces(workspace_ids)
        unread_map = self.unread_for_sessions(sessions)
        attention_map = self.attention_for_sessions(sessions)
        return [
            {
                "session_id": str(session.id),
                "workspace_id": str(session.workspace_id),
                "workspace_name": session.workspace_name or "",
                "title": session.title or "",
                "status": session.status,
                "mode": session.mode,
                "agent_name": session.agent_name,
                "harness_id": session.harness_id or "native",
                "model": session.model or "",
                "reasoning_effort": session.reasoning_effort or "",
                "unread": unread_map.get(session.id, False),
                "manual_unread": session.manual_unread_at is not None,
                **attention_map.get(session.id, NO_ATTENTION).as_row(),
                "updated_at": session.updated_at.isoformat(),
                "last_message_at": (
                    session.last_message_at or session.created_at
                ).isoformat(),
            }
            for session in sessions
        ]

    def mark_session_read(self, session_id: uuid.UUID) -> HarnessSession:
        """Persist that the user opened a harness session."""
        session = self.get_session(session_id)
        updated = self.sessions.mark_read(session)
        if updated.parent_id is None:
            self.events.emit_sync(updated.workspace_id)
            self.events.read(updated.id)
        return updated

    def mark_session_unread(self, session_id: uuid.UUID) -> HarnessSession:
        """Persist that the user explicitly marked a session unread."""
        session = self.get_session(session_id)
        updated = self.sessions.mark_unread(session)
        if updated.parent_id is None:
            self.events.emit_sync(updated.workspace_id)
        return updated

    def dismiss_notice(
        self, session_id: uuid.UUID, message_id: uuid.UUID
    ) -> HarnessMessage:
        """Dismiss the stopped/failed notice of one session message."""
        session = self.get_session(session_id)
        message = self.messages.get_by_id(message_id)
        if message is None or message.session_id != session.id:
            raise NotFoundError("HarnessMessage", str(message_id))
        return self.messages.dismiss_notice(message)

    def discard_unstarted(
        self,
        session_id: uuid.UUID,
        *,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        release: Callable[[], bool],
    ) -> bool:
        """Delete an empty, idle root chat whose first run was never admitted.

        The creator rolls back its own admission: ``release`` detaches the
        creator's references under the admission locks and returns False to
        keep the chat. Returns whether the chat was deleted; the caller
        publishes the feed change through its conversation events.
        """
        return self.workspace_admission.run_locked(
            workspace_id,
            partial(
                self.sessions.delete_unstarted_root,
                session_id,
                workspace_id=workspace_id,
                organization_id=organization_id,
                release=release,
            ),
        )

    def unread_for_sessions(
        self, sessions: list[HarnessSession]
    ) -> dict[uuid.UUID, bool]:
        """Return unread flags keyed by session id."""
        if not sessions:
            return {}
        latest_assistant_at = self.messages.latest_assistant_completed_at_by_session(
            [session.id for session in sessions]
        )
        return {
            session.id: self._is_conversation_unread(
                session,
                latest_assistant_at.get(session.id),
            )
            for session in sessions
        }

    def is_session_unread(self, session: HarnessSession) -> bool:
        """Return whether a single session has unread assistant work."""
        return self.unread_for_sessions([session]).get(session.id, False)

    @staticmethod
    def _is_conversation_unread(
        session: HarnessSession,
        latest_assistant_completed_at: datetime | None,
    ) -> bool:
        """Return True when the session is manually unread or has new work."""
        if session.manual_unread_at is not None:
            return True
        if session.status != HarnessSessionStatus.IDLE.value:
            return False
        if latest_assistant_completed_at is None:
            return False
        if session.last_read_at is None:
            return True
        return latest_assistant_completed_at > session.last_read_at

    def attention_for_sessions(
        self, sessions: list[HarnessSession]
    ) -> dict[uuid.UUID, SessionAttention]:
        """Return pending-gate attention flags keyed by session id.

        Child (subagent) gates count toward every ancestor in *sessions*,
        so a root conversation is marked when a descendant is waiting.
        """
        if not sessions:
            return {}
        workspace_ids = list({session.workspace_id for session in sessions})
        id_parents = self.sessions.list_id_parent_for_workspaces(workspace_ids)
        children_map: dict[uuid.UUID, list[uuid.UUID]] = {}
        all_ids: list[uuid.UUID] = []
        for session_id, parent_id in id_parents:
            all_ids.append(session_id)
            if parent_id is None:
                continue
            children_map.setdefault(parent_id, []).append(session_id)
        pending_perm_ids = self.permission_requests.pending_session_ids(all_ids)
        pending_question_ids = self.questions.pending_session_ids(all_ids)
        result: dict[uuid.UUID, SessionAttention] = {}
        for session in sessions:
            tree = _descendant_ids(session.id, children_map)
            result[session.id] = _attention(
                has_permission=any(sid in pending_perm_ids for sid in tree),
                has_question=any(sid in pending_question_ids for sid in tree),
            )
        return result


def _descendant_ids(
    session_id: uuid.UUID,
    children_map: dict[uuid.UUID, list[uuid.UUID]],
) -> list[uuid.UUID]:
    """Return *session_id* followed by descendant ids from *children_map*."""
    ids: list[uuid.UUID] = [session_id]
    queue: list[uuid.UUID] = [session_id]
    seen: set[uuid.UUID] = {session_id}
    while queue:
        current = queue.pop(0)
        for child_id in children_map.get(current, []):
            if child_id in seen:
                continue
            seen.add(child_id)
            ids.append(child_id)
            queue.append(child_id)
    return ids


def _forked_title(title: str) -> str:
    """Return the fork title (inspired by OpenCode ``getForkedTitle``)."""
    match = re.match(r"^(.+) \(fork #(\d+)\)$", (title or "").strip())
    if match:
        base = match.group(1)
        return f"{base} (fork #{int(match.group(2)) + 1})"
    return f"{(title or '').strip()} (fork #1)"
