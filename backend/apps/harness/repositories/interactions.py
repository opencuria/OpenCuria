"""Persistence for agent questions awaiting a user answer."""

from __future__ import annotations

import uuid

from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest, QuestionRequestStatus


class QuestionRequestRepository:
    """Data access for ``QuestionRequest`` records."""

    model = QuestionRequest

    @staticmethod
    def create(
        *,
        organization_id: uuid.UUID,
        session_id: uuid.UUID,
        questions: list[dict[str, object]],
        workspace_id: uuid.UUID | None = None,
        message_id: uuid.UUID | None = None,
        call_id: str = "",
    ) -> QuestionRequest:
        """Persist a pending question request."""
        return QuestionRequest.objects.create(
            organization_id=organization_id,
            workspace_id=workspace_id,
            session_id=session_id,
            message_id=message_id,
            call_id=call_id or "",
            questions=list(questions or []),
        )

    @staticmethod
    def get_by_id(request_id: uuid.UUID) -> QuestionRequest | None:
        """Fetch a question request by primary key."""
        return QuestionRequest.objects.filter(id=request_id).first()

    @staticmethod
    def list_pending_for_session(session_id: uuid.UUID) -> list[QuestionRequest]:
        """Return pending question requests for *session_id*."""
        return list(
            QuestionRequest.objects.filter(
                session_id=session_id,
                status=QuestionRequestStatus.PENDING,
            ).order_by("created_at")
        )

    @staticmethod
    def list_pending_for_sessions(
        session_ids: list[uuid.UUID],
    ) -> list[QuestionRequest]:
        """Return pending question requests for any of *session_ids*."""
        if not session_ids:
            return []
        return list(
            QuestionRequest.objects.filter(
                session_id__in=session_ids,
                status=QuestionRequestStatus.PENDING,
            ).order_by("created_at")
        )

    @staticmethod
    def pending_session_ids(session_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        """Return requested sessions with pending gates, without question bodies."""
        if not session_ids:
            return set()
        return set(
            QuestionRequest.objects.filter(
                session_id__in=session_ids,
                status=QuestionRequestStatus.PENDING,
            )
            .order_by()
            .values_list("session_id", flat=True)
            .distinct()
        )

    @staticmethod
    def resolve(
        request: QuestionRequest,
        *,
        answers: list[object],
        status: str,
    ) -> QuestionRequest:
        """Mark *request* answered/rejected and store answers."""
        request.answers = list(answers or [])
        request.status = status
        request.resolved_at = timezone.now()
        request.save(
            update_fields=["answers", "status", "resolved_at"],
        )
        return request
