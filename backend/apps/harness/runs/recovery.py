"""Recover persisted harness turns without starting live run orchestration."""

from __future__ import annotations

import uuid

from django.utils import timezone

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.models.sessions import HarnessMessage
from apps.harness.repositories.engine_runs import INTERRUPTED_ERROR
from apps.harness.repositories.run_recovery import RunRecoveryRepository

RESTARTED_ERROR = "Execution worker restarted before the run completed"


def is_lost_turn(assistant: HarnessMessage) -> bool:
    """Whether recovery ended this turn because its worker was gone."""
    return assistant.finish == "aborted" and assistant.error in {
        INTERRUPTED_ERROR,
        RESTARTED_ERROR,
        str(HandoverStateError()),
    }


class RunRecoveryService:
    """Own the harness state left over by a worker that is gone."""

    def __init__(self, repository: type[RunRecoveryRepository] | None = None) -> None:
        self.repository = repository or RunRecoveryRepository

    def settle_unowned(self) -> int:
        """Settle busy sessions and open answers without a run; count the answers."""
        return self.repository.settle_unowned(at=timezone.now(), error=RESTARTED_ERROR)

    def awaits_admission(self, session_id: uuid.UUID | None) -> bool:
        """Whether a requested start of the session was not answered yet."""
        return session_id is not None and self.repository.awaits_admission(session_id)

    def find_assistant(
        self, session_id: uuid.UUID | None, assistant: HarnessMessage | None
    ) -> HarnessMessage | None:
        """Prefer the linked assistant; repair a missing link from its session."""
        if assistant is None and session_id is not None:
            return self.repository.first_assistant(session_id)
        return assistant
