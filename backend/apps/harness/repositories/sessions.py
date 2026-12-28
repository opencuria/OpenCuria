"""Persistence for harness sessions, run reservations and edits."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any, NotRequired, TypedDict, Unpack

from django.db import transaction
from django.db.models import (
    Exists,
    F,
    OuterRef,
    Q,
    Subquery,
)
from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessMessageRole,
    HarnessPart,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.permissions.models import PermissionRequest
from apps.harness.repositories.engine_turns import HarnessEngineRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from common.workspace_sharing import chat_recipient
from common.write_fence import fenced_write, hold_write_fence


@dataclass(frozen=True)
class EditedRunOptions:
    """Run options an admitted user-message edit applies to its session."""

    model: str
    reasoning_effort: str
    #: State an external engine restarts from (Codex keeps its provider).
    engine_state: dict[str, Any] = field(default_factory=dict[str, Any])


class ForkFields(TypedDict):
    """Columns of a new root session; defaults are applied in ``_session_columns``."""

    #: Workspace of the session (required).
    workspace_id: uuid.UUID
    #: Organization of the session (required).
    organization_id: uuid.UUID
    #: Title; absent: "".
    title: NotRequired[str]
    #: Agent mode; absent: "build".
    mode: NotRequired[str]
    #: Agent; absent: "build".
    agent_name: NotRequired[str]
    #: Model reference; absent: "" (Auto).
    model: NotRequired[str]
    #: Reasoning effort; absent: "".
    reasoning_effort: NotRequired[str]
    #: Engine id; absent or "": "native".
    harness_id: NotRequired[str]
    #: Creator; absent: None.
    created_by_id: NotRequired[int | None]
    #: External engine state; absent or None: {}.
    engine_state: NotRequired[dict[str, Any] | None]


class SessionFields(ForkFields):
    """Columns of a new session; ``parent_id`` makes it a child session."""

    #: Parent of a child session; absent: None (a root session).
    parent_id: NotRequired[uuid.UUID | None]
    #: Id the caller chose; absent or None: a new one.
    id: NotRequired[uuid.UUID | None]


def _session_columns(fields: ForkFields) -> dict[str, object]:
    """Normalize the shared columns of a new session row."""
    return {
        "workspace_id": fields["workspace_id"],
        "organization_id": fields["organization_id"],
        "title": fields.get("title") or "",
        "mode": fields.get("mode", "build"),
        "agent_name": fields.get("agent_name", "build"),
        "model": fields.get("model") or "",
        "reasoning_effort": fields.get("reasoning_effort") or "",
        "harness_id": (fields.get("harness_id") or "native").strip(),
        "created_by_id": fields.get("created_by_id"),
        "engine_state": dict(fields.get("engine_state") or {}),
        "last_message_at": timezone.now(),
    }


class HarnessSessionRepository:
    """Data access for HarnessSession records."""

    model = HarnessSession

    @staticmethod
    @fenced_write()
    def create(**fields: Unpack[SessionFields]) -> HarnessSession:
        """Create a harness session bound to a workspace.

        Of two callers that chose the same id, the second gets the first's session.
        """
        session, _ = HarnessSession.objects.get_or_create(
            id=fields.get("id") or uuid.uuid4(),
            defaults={
                **_session_columns(fields),
                "parent_id": fields.get("parent_id"),
            },
        )
        return session

    @staticmethod
    def create_fork(**fields: Unpack[ForkFields]) -> HarnessSession:
        """Create a root fork session (parent always None, fresh usage)."""
        return HarnessSession.objects.create(
            **_session_columns(fields),
            parent_id=None,
            cost=0.0,
            tokens={},
            last_read_at=None,
            manual_unread_at=None,
        )

    @staticmethod
    def reserve_run(session_id: uuid.UUID, *, scheduled: bool = False) -> bool:
        """Mark a root/child session busy; run under the workspace admission lock.

        A scheduled launch rejects any other busy root observed at that boundary.
        Manual roots do not reject an already-running chat, so a scheduled run
        never blocks a user's later chat.
        """
        session = HarnessSession.objects.get(id=session_id)
        if session.status == HarnessSessionStatus.BUSY.value:
            return False
        if (
            scheduled
            and HarnessSession.objects.filter(
                workspace_id=session.workspace_id,
                parent__isnull=True,
                status=HarnessSessionStatus.BUSY,
            )
            .exclude(id=session_id)
            .exists()
        ):
            return False
        return (
            HarnessSession.objects.filter(id=session_id)
            .exclude(status=HarnessSessionStatus.BUSY)
            .update(status=HarnessSessionStatus.BUSY)
            == 1
        )

    @staticmethod
    def delete_unstarted_root(
        session_id: uuid.UUID,
        *,
        workspace_id: uuid.UUID,
        organization_id: uuid.UUID,
        release: Callable[[], bool],
    ) -> bool:
        """Delete an empty, idle root session its creator releases.

        Run under the workspace admission lock so deletion serializes with run
        admission. ``release`` runs under that lock and returns False to keep
        the chat.
        """
        session = (
            HarnessSession.objects.select_for_update()
            .filter(
                pk=session_id,
                workspace_id=workspace_id,
                organization_id=organization_id,
                parent__isnull=True,
                status=HarnessSessionStatus.IDLE,
            )
            .first()
        )
        if session is None or session.messages.exists() or session.children.exists():
            return False
        if not release():
            return False
        session.delete()
        return True

    @staticmethod
    def get_by_id(session_id: uuid.UUID) -> HarnessSession | None:
        """Fetch a session by ID."""
        return HarnessSession.objects.filter(id=session_id).first()

    @staticmethod
    def recipient_id(session_id: uuid.UUID) -> int | None:
        """Return the member notified about the session (``chat_recipient``)."""
        row = (
            HarnessSession.objects.filter(id=session_id)
            .values_list(
                "created_by_id", "workspace__created_by_id", "workspace__sharing"
            )
            .first()
        )
        if row is None or row[1] is None:
            return None
        starter_id, owner_id, sharing = row
        return chat_recipient(starter_id=starter_id, owner_id=owner_id, sharing=sharing)

    @staticmethod
    def get_depth(session_id: uuid.UUID) -> int:
        """Count persisted ancestors; reject broken or cross-scope ancestry."""
        session = HarnessSession.objects.get(id=session_id)
        depth = 0
        seen = {session.id}
        parent_id = session.parent_id
        while parent_id is not None:
            if parent_id in seen:
                raise ValueError("Cyclic subagent session ancestry")
            seen.add(parent_id)
            parent = (
                HarnessSession.objects.filter(
                    id=parent_id,
                    organization_id=session.organization_id,
                    workspace_id=session.workspace_id,
                )
                .only("parent_id")
                .first()
            )
            if parent is None:
                raise ValueError("Invalid subagent session ancestry")
            depth += 1
            parent_id = parent.parent_id
        return depth

    @staticmethod
    def get_for_workspace(
        session_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> HarnessSession | None:
        """Fetch a session only when it belongs to *workspace_id*."""
        return HarnessSession.objects.filter(
            id=session_id, workspace_id=workspace_id
        ).first()

    @staticmethod
    def list_for_workspace(workspace_id: uuid.UUID) -> list[HarnessSession]:
        """Return all sessions of a workspace ordered by creation."""
        return list(
            HarnessSession.objects.filter(workspace_id=workspace_id).order_by(
                "created_at"
            )
        )

    @staticmethod
    def list_descendant_ids(session_id: uuid.UUID) -> list[uuid.UUID]:
        """Return *session_id* followed by descendant ids (breadth-first).

        Reads one tree level per query: every timeline load walks the tree,
        and wide subagent fan-outs must not cost one query per session.
        """
        ids: list[uuid.UUID] = [session_id]
        seen: set[uuid.UUID] = {session_id}
        level: list[uuid.UUID] = [session_id]
        while level:
            children = HarnessSession.objects.filter(parent_id__in=level).values_list(
                "id", flat=True
            )
            level = [child_id for child_id in children if child_id not in seen]
            seen.update(level)
            ids.extend(level)
        return ids

    @staticmethod
    def existing_ids(
        workspace_id: uuid.UUID, session_ids: Collection[uuid.UUID]
    ) -> set[uuid.UUID]:
        """Return which of *session_ids* the workspace still has."""
        chats = HarnessSession.objects.filter(
            workspace_id=workspace_id, id__in=session_ids
        )
        return set(chats.values_list("id", flat=True))

    @staticmethod
    def list_by_ids(session_ids: list[uuid.UUID]) -> list[HarnessSession]:
        """Return sessions for *session_ids* (order not guaranteed)."""
        if not session_ids:
            return []
        return list(HarnessSession.objects.filter(id__in=session_ids))

    @staticmethod
    def agent_names_by_ids(session_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
        """Read gate attribution without loading resumable session state."""
        if not session_ids:
            return {}
        return dict(
            HarnessSession.objects.filter(id__in=session_ids)
            .order_by()
            .values_list("id", "agent_name")
        )

    @staticmethod
    def has_busy_for_workspace(workspace_id: uuid.UUID) -> bool:
        """Return True when any session in *workspace_id* is busy."""
        return bool(HarnessSessionRepository.busy_workspace_ids([workspace_id]))

    @staticmethod
    def busy_workspace_ids(workspace_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Return requested workspaces with any busy root or child session."""
        if not workspace_ids:
            return set()
        return set(
            HarnessSession.objects.filter(
                workspace_id__in=workspace_ids, status=HarnessSessionStatus.BUSY
            )
            .order_by()
            .values_list("workspace_id", flat=True)
            .distinct()
        )

    @staticmethod
    def list_busy_computeruse_for_workspace(
        workspace_id: uuid.UUID,
    ) -> list[HarnessSession]:
        """Return busy specialist and root runs currently using Computer Use."""
        latest = (
            HarnessMessage.objects.filter(
                session_id=OuterRef("message__session_id"), role="assistant"
            )
            .order_by("-created_at")
            .values("id")[:1]
        )
        parts = HarnessPart.objects.filter(
            message__session_id=OuterRef("pk"),
            message_id=Subquery(latest),
            input__tool__startswith="mcp_computer-use_cua_repl_",
        )
        return list(
            HarnessSession.objects.filter(
                workspace_id=workspace_id,
                status=HarnessSessionStatus.BUSY,
            )
            .annotate(_uses_computer_use=Exists(parts))
            .filter(Q(agent_name="computeruse") | Q(_uses_computer_use=True))
            .order_by("created_at")
        )

    @staticmethod
    def list_for_workspaces(workspace_ids: list[uuid.UUID]) -> list[HarnessSession]:
        """Return root sessions across *workspace_ids* (newest first).

        Each row carries its owning workspace's name as ``workspace_name``.
        """
        if not workspace_ids:
            return []
        return list(
            HarnessSession.objects.filter(
                workspace_id__in=workspace_ids,
                parent__isnull=True,
            )
            .annotate(workspace_name=F("workspace__name"))
            .order_by("-last_message_at")
        )

    @staticmethod
    def with_ancestors(session_ids: set[uuid.UUID]) -> set[uuid.UUID]:
        """Return *session_ids* and every session above them (a query per level)."""
        found = set(session_ids)
        level = found
        while level:
            parents = HarnessSession.objects.filter(
                id__in=level, parent__isnull=False
            ).order_by()
            level = set(parents.values_list("parent_id", flat=True)) - found
            found |= level
        return found

    @staticmethod
    def get_root_id(session: HarnessSession) -> uuid.UUID:
        """Return the top-level session id for *session*."""
        current_id = session.id
        parent_id = session.parent_id
        seen: set[uuid.UUID] = {current_id}
        while parent_id is not None:
            if parent_id in seen:
                break
            seen.add(parent_id)
            parent = (
                HarnessSession.objects.filter(id=parent_id)
                .only("id", "parent_id")
                .first()
            )
            if parent is None:
                break
            current_id = parent.id
            parent_id = parent.parent_id
        return current_id

    @staticmethod
    def mark_read(session: HarnessSession) -> HarnessSession:
        """Record that the user opened this session."""
        session.last_read_at = timezone.now()
        session.manual_unread_at = None
        session.save(update_fields=["last_read_at", "manual_unread_at", "updated_at"])
        return session

    @staticmethod
    def mark_unread(session: HarnessSession) -> HarnessSession:
        """Record that the user explicitly marked this session unread."""
        session.manual_unread_at = timezone.now()
        session.save(update_fields=["manual_unread_at", "updated_at"])
        return session

    @staticmethod
    def set_title(session: HarnessSession, title: str) -> HarnessSession:
        """Persist a session title."""
        session.title = (title or "").strip()[:255]
        session.save(update_fields=["title", "updated_at"])
        return session

    @staticmethod
    def set_generated_title(
        session_id: uuid.UUID, expected_title: str, title: str
    ) -> bool:
        """Replace the prompt fallback atomically; a manual rename always wins."""
        return (
            HarnessSession.objects.filter(id=session_id, title=expected_title).update(
                title=(title or "").strip()[:255], updated_at=timezone.now()
            )
            == 1
        )

    @staticmethod
    @fenced_write()
    def clear_summary(session_id: uuid.UUID) -> None:
        """Drop the status sentence once a new run of the session starts."""
        HarnessSession.objects.filter(id=session_id).exclude(summary="").update(
            summary=""
        )

    @staticmethod
    def set_summary_for_turn(
        session_id: uuid.UUID, assistant_message_id: uuid.UUID, summary: str
    ) -> bool:
        """Store the status sentence of a settled turn; False when outdated.

        Only applies while the session is idle and *assistant_message_id* is
        still its latest assistant message, so a slow generation cannot
        overwrite the state of a newer run.
        """
        latest_assistant_id = (
            HarnessMessage.objects.filter(
                session_id=OuterRef("pk"), role=HarnessMessageRole.ASSISTANT
            )
            .order_by("-position")
            .values("id")[:1]
        )
        return (
            HarnessSession.objects.filter(
                id=session_id, status=HarnessSessionStatus.IDLE
            )
            .annotate(latest_assistant_id=Subquery(latest_assistant_id))
            .filter(latest_assistant_id=assistant_message_id)
            .update(summary=(summary or "").strip()[:200])
            == 1
        )

    @staticmethod
    def commit_message_edit(
        session: HarnessSession,
        *,
        suffix_ids: list[uuid.UUID],
        child_ids: list[uuid.UUID],
        options: EditedRunOptions,
    ) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
        """Atomically replace an admitted edit's old timeline and run options."""
        with transaction.atomic():
            hold_write_fence()
            scope = Q(message_id__in=suffix_ids) | Q(message_id__isnull=True)
            permissions = PermissionRequest.objects.filter(
                scope, session_id=session.id, status="pending"
            )
            questions = QuestionRequest.objects.filter(
                scope, session_id=session.id, status="pending"
            )
            permission_ids = list(permissions.values_list("id", flat=True))
            question_ids = list(questions.values_list("id", flat=True))
            now = timezone.now()
            permissions.update(status="rejected", remember="once", resolved_at=now)
            questions.update(status="rejected", answers=[], resolved_at=now)
            HarnessSession.objects.filter(id__in=child_ids).delete()
            HarnessMessage.objects.filter(
                session_id=session.id, id__in=suffix_ids
            ).delete()
            updates: dict[str, object] = {
                "mode": session.mode,
                "agent_name": session.agent_name,
                "model": options.model,
                "reasoning_effort": options.reasoning_effort,
                "summary": "",
                "updated_at": now,
            }
            if session.harness_id != "native":
                HarnessEngineRepository.drop_session_copies(session.id)
                updates.update(
                    external_session_id="", engine_state=dict(options.engine_state)
                )
            HarnessSession.objects.filter(id=session.id).update(**updates)
            HarnessMessageRepository.dismiss_prior_notices(session.id)
            return permission_ids, question_ids

    @staticmethod
    def delete(session: HarnessSession) -> None:
        """Delete a harness session and its related rows."""
        session.delete()

    @staticmethod
    @fenced_write()
    def mark_status(session: HarnessSession, status: str) -> HarnessSession:
        """Persist a session status change (busy|idle)."""
        session.status = status
        session.save(update_fields=["status", "updated_at"])
        return session

    @staticmethod
    def set_mode(session: HarnessSession, mode: str) -> HarnessSession:
        """Persist mode (plan|build) and align primary agent_name when applicable."""
        session.mode = mode
        update_fields = ["mode", "updated_at"]
        if mode in ("plan", "build"):
            session.agent_name = mode
            update_fields.append("agent_name")
        session.save(update_fields=update_fields)
        return session

    @staticmethod
    @fenced_write()
    def set_model(session: HarnessSession, model: str) -> HarnessSession:
        """Persist the session model override for subsequent runs."""
        session.model = (model or "").strip()
        session.save(update_fields=["model", "updated_at"])
        return session

    @staticmethod
    def set_reasoning_effort(
        session: HarnessSession, reasoning_effort: str
    ) -> HarnessSession:
        """Persist the OpenRouter reasoning effort for subsequent runs."""
        session.reasoning_effort = (reasoning_effort or "").strip()
        session.save(update_fields=["reasoning_effort", "updated_at"])
        return session

    @staticmethod
    @fenced_write()
    def add_usage(
        session: HarnessSession,
        *,
        cost: float = 0.0,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
    ) -> HarnessSession:
        """Accumulate cost/tokens counters on a session, or change nothing."""
        counted = (session.tokens, session.cost)
        tokens = dict(session.tokens or {})
        tokens["prompt"] = int(tokens.get("prompt", 0)) + prompt_tokens
        tokens["completion"] = int(tokens.get("completion", 0)) + (completion_tokens)
        tokens["total"] = int(tokens.get("total", 0)) + total_tokens
        session.tokens = tokens
        session.cost = float(session.cost or 0.0) + float(cost or 0.0)
        try:
            session.save(update_fields=["tokens", "cost", "updated_at"])
        except BaseException:
            session.tokens, session.cost = counted
            raise
        return session
