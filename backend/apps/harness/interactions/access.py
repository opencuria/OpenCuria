"""Who may answer what a run asks."""

from __future__ import annotations

import uuid

from apps.harness.interactions.service import InteractionStores
from apps.harness.models.interactions import QuestionRequest
from apps.harness.permissions.models import PermissionRequest
from common.exceptions import AuthenticationError


class InteractionAccessService:
    """Keep the gates of a shared chat with the user whose run asks.

    An answer decides what the run does with its user's rights and accounts.
    Everyone else who uses the chat can only stop the run.
    """

    def __init__(self, stores: InteractionStores | None = None) -> None:
        """Read the requests and their runs from *stores*."""
        self._stores = stores or InteractionStores()

    def require_permission_answerer(self, request_id: uuid.UUID, user_id: int) -> None:
        """Require that *user_id* started the run that asks for the permission."""
        request = self._stores.permissions.requests.get_by_id(request_id)
        self._require_run_user(request, user_id)

    def require_question_answerer(self, question_id: uuid.UUID, user_id: int) -> None:
        """Require that *user_id* started the run that asks the question."""
        request = self._stores.questions.get_by_id(question_id)
        self._require_run_user(request, user_id)

    def _require_run_user(
        self, request: PermissionRequest | QuestionRequest | None, user_id: int
    ) -> None:
        """Compare the run's user; unknown requests are the resolver's to refuse."""
        if request is None or request.message_id is None:
            return
        run = self._stores.runs.get_by_answer(request.message_id)
        if run is not None and run.initiated_by_id not in (None, user_id):
            raise AuthenticationError(
                "Only the member whose message started this run can answer it"
            )
