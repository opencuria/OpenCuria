"""What an external engine's turn leaves with its chat, written by the run's owner."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, NotRequired, TypedDict, Unpack

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from apps.harness.models.engine_runs import (
    HarnessRun,
    HarnessRunStatus,
    HarnessTranscriptBatch,
)
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessPart,
    HarnessSession,
    HarnessSessionStatus,
)

_OPEN_RUN_STATES = (
    HarnessRunStatus.STARTING,
    HarnessRunStatus.RUNNING,
    HarnessRunStatus.CLOSING,
)
_TERMINAL_RUN_STATES = frozenset(
    {
        HarnessRunStatus.COMPLETED.value,
        HarnessRunStatus.INTERRUPTED.value,
        HarnessRunStatus.ERROR.value,
    }
)
_TEXT_PART_TYPES = ("text", "reasoning")


#: Resolves the provider a Codex conversation runs on from its model and
#: engine state (``engines.codex.catalog.codex_provider``).
CodexProviderResolver = Callable[[str, dict[str, Any] | None], str]


class AssistantShell(TypedDict):
    """How an owned attempt's assistant turn looks when it stops."""

    #: Finish reason of the assistant turn (required).
    finish: str
    #: Error text shown on the turn; absent: "".
    error: NotRequired[str]
    #: When the account whose limit ended the turn is available again; absent: None.
    retry_at: NotRequired[datetime | None]
    #: Final assistant text; absent or None: unchanged.
    assistant_content: NotRequired[str | None]
    #: Engine metadata of the turn; absent or None: unchanged.
    engine_meta: NotRequired[dict[str, Any] | None]


class TurnOutcome(AssistantShell):
    """How an owned attempt ends: run status, assistant turn and session totals."""

    #: Final run status (required).
    status: str
    #: Token totals to add to the session; absent or None: none.
    session_usage: NotRequired[dict[str, int] | None]
    #: Cost to add with session_usage; absent or None: 0.0.
    session_cost: NotRequired[float]
    #: Unflushed text appended to the last part; absent: "".
    tail_remainder: NotRequired[str]
    #: Engine state keys to merge; absent or None: none.
    engine_state_updates: NotRequired[dict[str, Any] | None]


def _message_updates(shell: AssistantShell, moment: datetime) -> dict[str, object]:
    updates: dict[str, object] = {
        "finish": shell["finish"],
        "error": shell.get("error", ""),
        "retry_at": shell.get("retry_at"),
        "completed_at": moment,
    }
    assistant_content = shell.get("assistant_content")
    if assistant_content is not None:
        updates["content"] = assistant_content
    engine_meta = shell.get("engine_meta")
    if engine_meta is not None:
        updates["engine_meta"] = dict(engine_meta)
    return updates


def _close_open_parts(
    message_id: uuid.UUID, moment: datetime, *, completed: bool
) -> None:
    """Complete text parts; tool parts end as errors unless the turn completed."""
    open_parts = HarnessPart.objects.filter(
        message_id=message_id, state__in=("pending", "running")
    )
    if completed:
        open_parts.update(state="completed", updated_at=moment)
        return
    open_parts.exclude(type__in=_TEXT_PART_TYPES).update(
        state="error", updated_at=moment
    )
    open_parts.filter(type__in=_TEXT_PART_TYPES).update(
        state="completed", updated_at=moment
    )


def _session_updates(
    session: HarnessSession, outcome: TurnOutcome, moment: datetime
) -> dict[str, object]:
    updates: dict[str, object] = {
        "status": HarnessSessionStatus.IDLE,
        "last_message_at": moment,
        "updated_at": moment,
    }
    session_usage = outcome.get("session_usage")
    if session_usage is not None:
        tokens = dict(session.tokens or {})
        for name in ("prompt", "completion", "total"):
            tokens[name] = int(tokens.get(name, 0)) + int(session_usage.get(name, 0))
        updates["tokens"] = tokens
        session_cost = outcome.get("session_cost") or 0.0
        updates["cost"] = float(session.cost or 0.0) + float(session_cost)
    engine_state_updates = outcome.get("engine_state_updates")
    if engine_state_updates:
        updates["engine_state"] = {
            **dict(session.engine_state or {}),
            **engine_state_updates,
        }
    return updates


def _append_tail(message_id: uuid.UUID, text: str) -> None:
    top = HarnessPart.objects.filter(message_id=message_id).aggregate(
        top=Max("position")
    )["top"]
    HarnessPart.objects.create(
        message_id=message_id,
        type="text",
        state="completed",
        output=text,
        meta={"step": None, "tail": True},
        position=(top or 0) + 1,
    )


class HarnessEngineRepository:
    """Owner-fenced writes of external engines: engine state and the turn's end."""

    @staticmethod
    def settle_owned_shell(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        *,
        now: datetime | None = None,
        **shell: Unpack[AssistantShell],
    ) -> bool:
        """Persist an owner-fenced assistant shell while the run remains unresolved."""
        moment = now or timezone.now()
        with transaction.atomic():
            attempt = (
                HarnessRun.objects.select_for_update()
                .filter(id=run_id, owner_token=owner_token, status__in=_OPEN_RUN_STATES)
                .first()
            )
            if attempt is None:
                return False
            HarnessMessage.objects.filter(id=attempt.assistant_message_id).update(
                **_message_updates(shell, moment)
            )
            _close_open_parts(attempt.assistant_message_id, moment, completed=False)
            return True

    @staticmethod
    def finalize_owned_turn(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        *,
        now: datetime | None = None,
        **outcome: Unpack[TurnOutcome],
    ) -> bool:
        """Atomically finish an owned attempt, assistant turn and busy session."""
        status = outcome["status"]
        if status not in _TERMINAL_RUN_STATES:
            raise ValueError("status must be terminal")
        moment = now or timezone.now()
        with transaction.atomic():
            attempt = (
                HarnessRun.objects.select_for_update()
                .filter(id=run_id, owner_token=owner_token, status__in=_OPEN_RUN_STATES)
                .select_related("session")
                .first()
            )
            if attempt is None:
                return False
            changed = HarnessRun.objects.filter(
                id=attempt.id, owner_token=owner_token, status__in=_OPEN_RUN_STATES
            ).update(
                status=status,
                error="Engine run failed." if outcome.get("error") else "",
                heartbeat_at=moment,
                completed_at=moment,
            )
            if not changed:
                return False
            HarnessMessage.objects.filter(id=attempt.assistant_message_id).update(
                **_message_updates(outcome, moment)
            )
            HarnessSession.objects.filter(id=attempt.session_id).update(
                **_session_updates(attempt.session, outcome, moment)
            )
            tail = outcome.get("tail_remainder", "")
            if tail:
                _append_tail(attempt.assistant_message_id, tail)
            _close_open_parts(
                attempt.assistant_message_id,
                moment,
                completed=status == HarnessRunStatus.COMPLETED.value,
            )
            return True

    @staticmethod
    def store_engine_state_if_owner(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        session_id: uuid.UUID,
        engine_state: dict[str, Any],
        *,
        codex_provider: CodexProviderResolver,
    ) -> bool:
        """Replace the engine state of the chat while this run still owns writes.

        *codex_provider* resolves the provider a Codex conversation is bound to,
        which the engine state always names and never changes.
        """
        with transaction.atomic():
            owned = HarnessRun.objects.select_for_update().filter(
                id=run_id,
                owner_token=owner_token,
                session_id=session_id,
                status__in=_OPEN_RUN_STATES,
            )
            if not owned.exists():
                return False
            session = HarnessSession.objects.select_for_update().get(id=session_id)
            state = dict(engine_state)
            if session.harness_id == "codex":
                provider_id = codex_provider(session.model, session.engine_state)
                if state.get("provider_id", provider_id) != provider_id:
                    raise ValueError("Codex conversation provider cannot be changed")
                state["provider_id"] = provider_id
            session.engine_state = state
            # Releases before 1.0 begin a new session where they see none.
            session.external_session_id = ""
            session.save(
                update_fields=["external_session_id", "engine_state", "updated_at"]
            )
            HarnessEngineRepository.drop_session_copies(session_id)
            return True

    @staticmethod
    def drop_session_copies(session_id: uuid.UUID) -> None:
        """Delete what releases before 1.0 copied of the chat's engine session.

        LEGACY(engine-session-copies): nothing reads these rows any more.
        """
        HarnessTranscriptBatch.objects.filter(session_id=session_id).delete()
