"""Persisted conversation and gate reads for the activity service."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.db.models import F, OuterRef, Q, QuerySet, Subquery

from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.todos.models import Todo

# Match the activity service's immutable DTOs, excluding answer/runtime payloads.
_SESSION_FIELDS = (
    "id",
    "organization_id",
    "workspace_id",
    "title",
    "status",
    "last_read_at",
    "workspace__name",
    "workspace__created_by_id",
    "workspace__sharing",
    "created_by_id",
)
_ASSISTANT_FIELDS = ("id", "created_at", "completed_at", "finish", "error")


def _latest_assistant() -> QuerySet[HarnessMessage]:
    """Assistant turns of the outer session, the latest first."""
    return HarnessMessage.objects.filter(
        session_id=OuterRef("pk"), role="assistant"
    ).order_by("-position")


def _roots(org_id: uuid.UUID, user_id: int) -> QuerySet[HarnessSession]:
    """Roots the user started or whose workspace they own.

    Each is annotated with its latest assistant turn's start and completion.
    """
    latest = _latest_assistant()
    return (
        HarnessSession.objects.select_related("workspace")
        .only(*_SESSION_FIELDS)
        .filter(
            Q(created_by_id=user_id) | Q(workspace__created_by_id=user_id),
            organization_id=org_id,
            workspace__organization_id=org_id,
            parent__isnull=True,
        )
        .annotate(
            latest_assistant_created_at=Subquery(latest.values("created_at")[:1]),
            latest_assistant_completed_at=Subquery(latest.values("completed_at")[:1]),
        )
    )


class ConversationActivityRepository:
    """Load activity state without exposing queries to consuming contexts."""

    @staticmethod
    def root_session(session_id: uuid.UUID) -> HarnessSession | None:
        """Load a root whose workspace still belongs to its organization."""
        return (
            HarnessSession.objects.select_related("workspace")
            .only(*_SESSION_FIELDS)
            .filter(
                id=session_id,
                parent__isnull=True,
                workspace__organization_id=F("organization_id"),
            )
            .first()
        )

    @staticmethod
    def latest_assistant(session_id: uuid.UUID) -> HarnessMessage | None:
        """Load the most recent assistant turn, including unfinished turns."""
        return (
            HarnessMessage.objects.filter(session_id=session_id, role="assistant")
            .only(*_ASSISTANT_FIELDS)
            .order_by("-position")
            .first()
        )

    @staticmethod
    def root_message(message_id: uuid.UUID) -> HarnessMessage | None:
        """Load an assistant turn with its root and current workspace scope."""
        return (
            HarnessMessage.objects.select_related("session__workspace")
            .only(
                *_ASSISTANT_FIELDS,
                "session_id",
                *(f"session__{field}" for field in _SESSION_FIELDS),
            )
            .filter(
                id=message_id,
                role="assistant",
                session__parent__isnull=True,
                session__workspace__organization_id=F("session__organization_id"),
            )
            .first()
        )

    @staticmethod
    def session_parents(
        session_ids: set[uuid.UUID],
    ) -> dict[uuid.UUID, uuid.UUID | None]:
        """Load one ancestry frontier, omitting missing sessions."""
        return dict(
            HarnessSession.objects.filter(id__in=session_ids)
            .order_by()
            .values_list("id", "parent_id")
        )

    @staticmethod
    def busy_roots(org_id: uuid.UUID, user_id: int) -> list[HarnessSession]:
        """Load busy roots the user started or whose workspace they own.

        Each comes with its latest assistant turn's start and completion; the
        service keeps those the user hears about.
        """
        return list(
            _roots(org_id, user_id).filter(status="busy").order_by("-updated_at")
        )

    @staticmethod
    def todo_states(
        session_ids: list[uuid.UUID],
    ) -> list[tuple[uuid.UUID, str, datetime]]:
        """Load the status and age of every to-do of the given sessions."""
        return list(
            Todo.objects.filter(session_id__in=session_ids)
            .order_by()
            .values_list("session_id", "status", "created_at")
        )

    @staticmethod
    def finished_roots(
        org_id: uuid.UUID, user_id: int, since: datetime, *, read_since: datetime | None
    ) -> list[HarnessSession]:
        """Load roots whose latest assistant turn completed after *since*.

        Like :meth:`busy_roots`, the roots the user started or whose
        workspace they own. Roots read after that turn completed are left
        out, except those read after *read_since*. Each root is annotated
        with the turn's start, completion time, finish reason and error, most
        recent first.
        """
        unread = Q(last_read_at__isnull=True) | Q(
            last_read_at__lt=F("latest_assistant_completed_at")
        )
        if read_since is not None:
            unread |= Q(last_read_at__gt=read_since)
        latest = _latest_assistant()
        return list(
            _roots(org_id, user_id)
            .annotate(
                latest_assistant_finish=Subquery(latest.values("finish")[:1]),
                latest_assistant_error=Subquery(latest.values("error")[:1]),
            )
            .filter(latest_assistant_completed_at__gt=since)
            .filter(unread)
            .order_by("-latest_assistant_completed_at", "-id")
        )

    @staticmethod
    def pending_session_ids(
        org_id: uuid.UUID,
        workspace_ids: list[uuid.UUID],
        *,
        permissions: bool,
    ) -> list[uuid.UUID]:
        """Load sessions with pending gates, restricted to busy sessions."""
        busy_ids = HarnessSession.objects.filter(
            organization_id=org_id,
            workspace_id__in=workspace_ids,
            status="busy",
        ).values_list("id", flat=True)
        model = PermissionRequest if permissions else QuestionRequest
        return list(
            model.objects.filter(
                organization_id=org_id,
                session_id__in=busy_ids,
                status="pending",
            )
            .values_list("session_id", flat=True)
            .distinct()
        )

    @staticmethod
    def pending_gate(
        request_id: uuid.UUID,
        org_id: uuid.UUID,
        workspace_id: uuid.UUID,
        *,
        permissions: bool,
    ) -> bool:
        """Check a specific gate in its exact organization and workspace."""
        model = PermissionRequest if permissions else QuestionRequest
        return model.objects.filter(
            id=request_id,
            organization_id=org_id,
            workspace_id=workspace_id,
            status="pending",
        ).exists()

    @staticmethod
    def recent_completions(since: datetime) -> list[uuid.UUID]:
        """Load root assistant turns completed since the repair cutoff."""
        return list(
            HarnessMessage.objects.filter(
                role="assistant",
                session__parent__isnull=True,
                completed_at__gte=since,
            ).values_list("id", flat=True)
        )

    @staticmethod
    def recent_pending_requests(
        since: datetime, *, permissions: bool
    ) -> list[tuple[uuid.UUID, uuid.UUID]]:
        """Load fresh unanswered gates belonging to busy sessions."""
        busy = HarnessSession.objects.filter(status="busy").values("id")
        model = PermissionRequest if permissions else QuestionRequest
        return list(
            model.objects.filter(
                status="pending", session_id__in=busy, created_at__gte=since
            ).values_list("id", "session_id")
        )
