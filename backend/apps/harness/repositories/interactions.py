"""Persistence for agent questions awaiting a user answer."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from typing import NotRequired, TypedDict, Unpack

from django.utils import timezone

from apps.harness.models.interactions import QuestionRequest, QuestionRequestStatus


class NewQuestionRequest(TypedDict):
    """A pending question request and where the agent asked it."""

    #: Organization of the session (required).
    organization_id: uuid.UUID
    #: Session whose run asks (required).
    session_id: uuid.UUID
    #: The questions to answer (required).
    questions: list[dict[str, object]]
    #: Workspace of the session; absent: None.
    workspace_id: NotRequired[uuid.UUID | None]
    #: Assistant message of the call; absent: None.
    message_id: NotRequired[uuid.UUID | None]
    #: Tool call that asked; absent: "".
    call_id: NotRequired[str]


class QuestionRequestRepository:
    """Data access for ``QuestionRequest`` records."""

    model = QuestionRequest

    @staticmethod
    def create(**request: Unpack[NewQuestionRequest]) -> QuestionRequest:
        """Persist a pending question request."""
        return QuestionRequest.objects.create(
            organization_id=request["organization_id"],
            workspace_id=request.get("workspace_id"),
            session_id=request["session_id"],
            message_id=request.get("message_id"),
            call_id=request.get("call_id", ""),
            questions=list(request["questions"]),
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
    def pending_session_ids(organization_ids: Collection[uuid.UUID]) -> set[uuid.UUID]:
        """Return the sessions with pending gates, without question bodies."""
        if not organization_ids:
            return set()
        return set(
            QuestionRequest.objects.filter(
                organization_id__in=organization_ids,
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
