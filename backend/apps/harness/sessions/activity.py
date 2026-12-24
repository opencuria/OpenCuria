"""Conversation activity shared with consumers of harness lifecycle events.

The harness owns root ancestry, turn outcomes and pending-gate interpretation.
Consumers receive immutable metadata with no models, prompts or tool output.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.utils import timezone

from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.activity import ConversationActivityRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.todos.models import TodoStatus
from common.generated import realtime_frontend as frontend_events
from common.workspace_sharing import chat_recipient


@dataclass(frozen=True)
class ConversationActivity:
    """Conversation metadata and who hears about it, observed at read time."""

    id: uuid.UUID
    organization_id: uuid.UUID
    workspace_id: uuid.UUID
    #: The member notified about the conversation (``chat_recipient``).
    recipient_id: int | None
    #: The starter and the workspace owner: a changed share moves the
    #: conversation from one's phone to the other's.
    party_ids: frozenset[int]
    workspace_name: str
    title: str
    status: str


@dataclass(frozen=True)
class AssistantActivity:
    """Turn identity and outcome; completed_at distinguishes unfinished turns."""

    id: uuid.UUID
    completed_at: datetime | None
    phase: str
    #: The conversation was read after the turn completed.
    is_read: bool = False


@dataclass(frozen=True)
class RunSteps:
    """Progress through the to-do list the agent wrote during a turn."""

    done: int
    total: int


@dataclass(frozen=True)
class ActivityRow:
    """A conversation's current turn: running, waiting or finished.

    ``finished_at`` is set for finished turns (``completed``, ``error`` or
    ``interrupted``) only, ``read_at`` for those the user has read, and
    ``started_at`` as soon as the turn exists.
    """

    conversation: ConversationActivity
    phase: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    read_at: datetime | None = None
    steps: RunSteps | None = None


class ConversationActivityService:
    """Interpret durable conversation state independently of live execution."""

    def __init__(
        self, *, repository: type[ConversationActivityRepository] | None = None
    ) -> None:
        """Use harness persistence without depending on activity consumers."""
        self.repo = repository or ConversationActivityRepository

    def source(
        self, session_id: uuid.UUID
    ) -> tuple[ConversationActivity, AssistantActivity | None] | None:
        """Return an in-scope root conversation and its latest assistant turn."""
        session = self.repo.root_session(session_id)
        if session is None:
            return None
        message = self.repo.latest_assistant(session.id)
        assistant = self._assistant(message, session.last_read_at) if message else None
        return self._conversation(session), assistant

    def message_source(
        self, message_id: uuid.UUID
    ) -> tuple[ConversationActivity, AssistantActivity] | None:
        """Resolve a root assistant turn without exposing child completions."""
        message = self.repo.root_message(message_id)
        if message is None:
            return None
        session = message.session
        return (
            self._conversation(session),
            self._assistant(message, session.last_read_at),
        )

    def root_id(self, session_id: uuid.UUID) -> uuid.UUID | None:
        """Resolve a child to its root without a depth cap; reject broken cycles."""
        return self._root_ids({session_id})[session_id]

    def _root_ids(
        self, session_ids: set[uuid.UUID]
    ) -> dict[uuid.UUID, uuid.UUID | None]:
        """Read shared ancestors once per call, one query per tree level."""
        parents: dict[uuid.UUID, uuid.UUID | None] = {}
        seen: set[uuid.UUID] = set()
        pending = session_ids
        while pending:
            rows = self.repo.session_parents(pending)
            parents.update(rows)
            seen.update(pending)
            pending = {
                parent
                for parent in rows.values()
                if parent is not None and parent not in seen
            }

        resolved: dict[uuid.UUID, uuid.UUID | None] = {}
        for session_id in session_ids:
            current = session_id
            path: set[uuid.UUID] = set()
            while current not in resolved:
                if current in path or current not in parents:
                    root = None
                    break
                path.add(current)
                parent = parents[current]
                if parent is None:
                    root = current
                    break
                current = parent
            else:
                root = resolved[current]
            resolved.update((ancestor, root) for ancestor in path)
        return {session_id: resolved.get(session_id) for session_id in session_ids}

    def active_rows(self, org_id: uuid.UUID, user_id: int) -> list[ActivityRow]:
        """Derive busy root activity, attributing child gates to their own root.

        Only the conversations *user_id* hears about count.
        """
        sessions = [
            session
            for session in self.repo.busy_roots(org_id, user_id)
            if self._recipient(session) == user_id
            and session.latest_assistant_completed_at is None
        ]
        if not sessions:
            return []
        workspace_ids = [session.workspace_id for session in sessions]
        permission_ids = set(
            self.repo.pending_session_ids(org_id, workspace_ids, permissions=True)
        )
        question_ids = set(
            self.repo.pending_session_ids(org_id, workspace_ids, permissions=False)
        )
        roots = self._root_ids(permission_ids | question_ids)
        permission_roots = {roots[session_id] for session_id in permission_ids}
        question_roots = {roots[session_id] for session_id in question_ids}
        steps = self._steps(
            {session.id: session.latest_assistant_created_at for session in sessions}
        )
        result: list[ActivityRow] = []
        for session in sessions:
            phase = "running"
            if session.id in permission_roots:
                phase = "waiting_for_approval"
            elif session.id in question_roots:
                phase = "waiting_for_input"
            result.append(
                ActivityRow(
                    self._conversation(session),
                    phase,
                    started_at=session.latest_assistant_created_at,
                    steps=steps.get(session.id),
                )
            )
        return result

    def _steps(
        self, started: dict[uuid.UUID, datetime | None]
    ) -> dict[uuid.UUID, RunSteps]:
        """Count the to-dos written since each session's turn started.

        A write replaces the whole list, so older to-dos are what an earlier
        turn left behind. Cancelled ones do not count.
        """
        states: dict[uuid.UUID, list[str]] = {}
        for session_id, status, written_at in self.repo.todo_states(list(started)):
            started_at = started[session_id]
            if started_at is None or written_at < started_at:
                continue
            if status != TodoStatus.CANCELLED.value:
                states.setdefault(session_id, []).append(status)
        return {
            session_id: RunSteps(
                statuses.count(TodoStatus.COMPLETED.value), len(statuses)
            )
            for session_id, statuses in states.items()
        }

    def finished_rows(
        self,
        org_id: uuid.UUID,
        user_id: int,
        *,
        since: datetime,
        read_since: datetime | None = None,
    ) -> list[ActivityRow]:
        """Roots whose latest turn finished after *since*, most recent first.

        Only the conversations *user_id* hears about count; a conversation
        read after its turn finished is left out, unless that was after
        *read_since*.
        """
        return [
            ActivityRow(
                self._conversation(session),
                self._phase(
                    session.latest_assistant_finish, session.latest_assistant_error
                ),
                started_at=session.latest_assistant_created_at,
                finished_at=session.latest_assistant_completed_at,
                read_at=session.last_read_at
                if self._is_read(
                    session.latest_assistant_completed_at, session.last_read_at
                )
                else None,
            )
            for session in self.repo.finished_roots(
                org_id, user_id, since, read_since=read_since
            )
            if self._recipient(session) == user_id
        ]

    def pending_gate(
        self, request_id: str, phase: str, org_id: uuid.UUID, workspace_id: str
    ) -> bool:
        """Revalidate an exact pending gate independently of activity list limits."""
        try:
            request_uuid = uuid.UUID(request_id)
            workspace_uuid = uuid.UUID(workspace_id)
            return self.repo.pending_gate(
                request_uuid,
                org_id,
                workspace_uuid,
                permissions=phase == "waiting_for_approval",
            )
        except (ValueError, TypeError):
            return False

    def recent_completions(self) -> list[uuid.UUID]:
        """Find root completions for repair after interrupted event delivery."""
        return self.repo.recent_completions(timezone.now() - timedelta(minutes=15))

    def recent_attention_events(self) -> list[tuple[str, dict[str, str]]]:
        """Reconstruct fresh unanswered gate events from durable harness state."""
        result: list[tuple[str, dict[str, str]]] = []
        for permissions, event in (
            (True, frontend_events.HARNESS_PERMISSION_REQUIRED),
            (False, frontend_events.HARNESS_QUESTION_REQUIRED),
        ):
            for request_id, session_id in self.repo.recent_pending_requests(
                timezone.now() - timedelta(minutes=15), permissions=permissions
            ):
                result.append(
                    (
                        event,
                        {"request_id": str(request_id), "session_id": str(session_id)},
                    )
                )
        return result

    @staticmethod
    def _recipient(session: HarnessSession) -> int | None:
        """Return the member notified about a root conversation."""
        owner_id = session.workspace.created_by_id
        if owner_id is None:
            return None
        return chat_recipient(
            starter_id=session.created_by_id,
            owner_id=owner_id,
            sharing=session.workspace.sharing,
        )

    @classmethod
    def _conversation(cls, session: HarnessSession) -> ConversationActivity:
        return ConversationActivity(
            id=session.id,
            organization_id=session.organization_id,
            workspace_id=session.workspace_id,
            recipient_id=cls._recipient(session),
            party_ids=frozenset(
                user_id
                for user_id in (session.created_by_id, session.workspace.created_by_id)
                if user_id is not None
            ),
            workspace_name=session.workspace.name,
            title=session.title,
            status=session.status,
        )

    @classmethod
    def _assistant(
        cls, message: HarnessMessage, last_read_at: datetime | None
    ) -> AssistantActivity:
        return AssistantActivity(
            message.id,
            message.completed_at,
            cls._phase(message.finish, message.error),
            is_read=cls._is_read(message.completed_at, last_read_at),
        )

    @staticmethod
    def _is_read(completed_at: datetime | None, last_read_at: datetime | None) -> bool:
        """Whether the user opened the conversation after its turn completed."""
        return (
            completed_at is not None
            and last_read_at is not None
            and last_read_at >= completed_at
        )

    @staticmethod
    def _phase(finish: str | None, error: str | None) -> str:
        """How a finished turn ended; a user stop wins over its abort error."""
        if finish in {"abort", "aborted", "cancelled", "interrupted"}:
            return "interrupted"
        if error or finish == "error":
            return "error"
        return "completed"


class WorkspaceSessionActivity:
    """Which workspaces have busy agent sessions, for runner-side decisions."""

    @staticmethod
    def has_busy_computeruse_session(workspace_id: uuid.UUID) -> bool:
        """Return True when a computer-use session is busy in the workspace."""
        return bool(
            HarnessSessionRepository.list_busy_computeruse_for_workspace(workspace_id)
        )

    @staticmethod
    def has_busy_session(workspace_id: uuid.UUID) -> bool:
        """Return True when any agent session in the workspace is busy."""
        return HarnessSessionRepository.has_busy_for_workspace(workspace_id)

    @staticmethod
    def busy_workspace_ids(workspace_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Return requested workspaces with busy root or child sessions."""
        return HarnessSessionRepository.busy_workspace_ids(workspace_ids)
