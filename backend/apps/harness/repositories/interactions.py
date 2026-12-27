"""Persistence for agent questions awaiting a user answer."""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import NotRequired, TypedDict, Unpack

from apps.harness.models.interactions import QuestionRequest, QuestionRequestStatus
from apps.harness.permissions.requests import consume_request, settle_request
from common.write_fence import fenced_write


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
    @fenced_write()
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
    def find_asked(
        *,
        session_id: uuid.UUID,
        message_id: uuid.UUID,
        call_id: str,
        questions: list[dict[str, object]],
    ) -> QuestionRequest | None:
        """Return the request a repeated call asked before, if its answer is unused.

        A call keeps its ID; engines that repeat it under a new one are matched
        by their questions.
        """
        unused = QuestionRequest.objects.filter(
            session_id=session_id, message_id=message_id, consumed_at__isnull=True
        ).order_by("created_at")
        by_call = unused.filter(call_id=call_id).first() if call_id else None
        return by_call or unused.filter(questions=questions).first()

    @staticmethod
    def resolve(
        request: QuestionRequest, *, answers: list[object], status: str
    ) -> bool:
        """Answer or reject a pending *request*.

        Returns False, and stores nothing, when it was answered before.
        """
        return settle_request(
            QuestionRequest.objects.all(),
            request.id,
            answers=list(answers or []),
            status=status,
        )

    @staticmethod
    def consume(request_id: uuid.UUID, at: datetime) -> bool:
        """Use the answer; False when there is none or it was used before."""
        return consume_request(QuestionRequest.objects.all(), request_id, at)
