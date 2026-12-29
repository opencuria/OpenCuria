"""Durable ownership of the runs of all engines."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime

from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from apps.harness.models.commands import (
    HarnessExecutionHeartbeat,
    HarnessSteeringSnapshot,
)
from apps.harness.models.engine_runs import (
    LIVE_RUN_STATUSES,
    HarnessHandoverStatus,
    HarnessRun,
    HarnessRunStatus,
)
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessMessageRole,
    HarnessPart,
    HarnessSession,
    HarnessSessionStatus,
)
from apps.harness.repositories.run_recovery import RunRecoveryRepository
from common.exceptions import ConflictError

#: States in which the owner still advances the turn.
_WRITABLE_STATUSES = (HarnessRunStatus.STARTING, HarnessRunStatus.RUNNING)
INTERRUPTED_ERROR = "Run interrupted after worker ownership expired."
UNFINISHED_ERROR = "Run ended before its answer was complete."


def _answered_status(message: HarnessMessage) -> HarnessRunStatus:
    """Return how a run ended from its stored answer."""
    if message.finish == "aborted":
        return HarnessRunStatus.INTERRUPTED
    return HarnessRunStatus.ERROR if message.error else HarnessRunStatus.COMPLETED


def _end_answer(
    message_id: uuid.UUID, moment: datetime, *, finish: str, error: str
) -> None:
    """Store why an answer that is still open ends here."""
    HarnessMessage.objects.filter(id=message_id).update(
        finish=finish, error=error, completed_at=moment
    )


def _close_open_work(run: HarnessRun, moment: datetime) -> None:
    """Fail the parts of an ended answer that still run and reject its gates."""
    HarnessPart.objects.filter(
        message_id=run.assistant_message_id, state__in=("pending", "running")
    ).update(state="error", updated_at=moment)
    RunRecoveryRepository.reject_pending_inputs(
        {run.session_id}, message_id=run.assistant_message_id, at=moment
    )


class HarnessRunRepository:
    """Database access for durable run attempts and owner-token fencing."""

    model = HarnessRun

    @staticmethod
    def create_attempt(
        *,
        session_id: uuid.UUID,
        assistant_message_id: uuid.UUID,
        user_id: object | None = None,
        harness_id: str = "native",
        worker_id: uuid.UUID | None = None,
    ) -> HarnessRun:
        """Create a unique live attempt for the supplied assistant turn."""
        with transaction.atomic():
            # Admissions of one session wait for each other.
            session = HarnessSession.objects.select_for_update(no_key=True).get(
                id=session_id
            )
            engine_id = (harness_id or "").strip()
            if not engine_id or session.harness_id != engine_id:
                raise ValueError("Run attempt must match the session's engine")
            message = HarnessMessage.objects.filter(
                id=assistant_message_id,
                session_id=session_id,
                role=HarnessMessageRole.ASSISTANT,
            ).first()
            if message is None or message.harness_id != engine_id:
                raise ValueError(
                    "assistant_message must belong to the session and engine"
                )
            if HarnessRun.objects.filter(
                session_id=session_id, status__in=LIVE_RUN_STATUSES
            ).exists():
                raise ConflictError("Harness session already has an unresolved run")
            if (
                worker_id is not None
                and not HarnessExecutionHeartbeat.objects.filter(
                    owner_id=worker_id
                ).exists()
            ):
                # Declared dead while it stood still: its requests were answered.
                raise ConflictError(
                    "This execution worker was replaced", code="execution_lost"
                )
            try:
                return HarnessRun.objects.create(
                    session=session,
                    assistant_message=message,
                    organization_id=session.organization_id,
                    initiated_by_id=user_id,
                    harness_id=engine_id[:16],
                    worker_id=worker_id,
                )
            except IntegrityError as exc:
                # The partial unique constraint is the final admission fence for
                # concurrent requests. Keep its DB details out of the response.
                raise ConflictError(
                    "Harness session already has an unresolved run"
                ) from exc

    @staticmethod
    def get_by_id(run_id: uuid.UUID | str) -> HarnessRun | None:
        """Return one attempt with its session and assistant turn."""
        return (
            HarnessRun.objects.select_related("session", "assistant_message")
            .filter(id=run_id)
            .first()
        )

    @staticmethod
    def get_by_answer(message_id: uuid.UUID) -> HarnessRun | None:
        """Return the run that writes, or wrote, this assistant message."""
        return HarnessRun.objects.filter(assistant_message_id=message_id).first()

    @staticmethod
    def list_open_for_sessions(session_ids: list[uuid.UUID]) -> list[HarnessRun]:
        """Return unresolved engine attempts for an abort closure."""
        if not session_ids:
            return []
        return list(
            HarnessRun.objects.filter(
                session_id__in=session_ids,
                status__in=LIVE_RUN_STATUSES,
            ).only("id", "session_id", "status", "lease_id", "worker_id")
        )

    @staticmethod
    def get_open_for_session(session_id: uuid.UUID | str) -> HarnessRun | None:
        """Return the newest unresolved attempt for a session."""
        return (
            HarnessRun.objects.select_related("assistant_message")
            .filter(session_id=session_id, status__in=LIVE_RUN_STATUSES)
            .order_by("-created_at", "-id")
            .first()
        )

    @staticmethod
    def _unhandled() -> QuerySet[HarnessRun]:
        """Live runs except those that wait for the next worker to adopt them."""
        return HarnessRun.objects.filter(status__in=LIVE_RUN_STATUSES).exclude(
            handover_status=HarnessHandoverStatus.READY
        )

    @classmethod
    def list_ownerless(cls) -> list[HarnessRun]:
        """Return the live runs whose worker ended or was given up.

        A closing run without a worker is a recovery that could not finish. A
        run without a worker that is not closing belongs to a worker of the
        previous release; only :meth:`list_overdue` tells whether that one died.
        LEGACY(worker-without-ownership)
        """
        present = HarnessExecutionHeartbeat.objects.filter(
            owner_id=OuterRef("worker_id")
        )
        return list(
            cls._unhandled()
            .filter(
                (Q(worker_id__isnull=False) & ~Exists(present))
                | Q(worker_id__isnull=True, status=HarnessRunStatus.CLOSING)
            )
            .order_by("created_at")
        )

    @classmethod
    def list_overdue(cls, overdue: datetime) -> list[HarnessRun]:
        """Return the live runs that nobody renewed since *overdue*."""
        return list(
            cls._unhandled().filter(heartbeat_at__lte=overdue).order_by("created_at")
        )

    @staticmethod
    def is_abandoned(
        run: HarnessRun, *, by: uuid.UUID | None, overdue: datetime
    ) -> bool:
        """Whether nobody drives *run*, known to the worker *by* not to do so."""
        if run.handover_status == HarnessHandoverStatus.READY.value:
            return False
        if run.heartbeat_at <= overdue:
            return True
        if run.worker_id is None:
            return run.status == HarnessRunStatus.CLOSING.value
        if run.worker_id == by:
            return True
        return not HarnessExecutionHeartbeat.objects.filter(
            owner_id=run.worker_id
        ).exists()

    @staticmethod
    def start_if_owner(run_id: uuid.UUID, owner_token: uuid.UUID) -> bool:
        """Move a freshly created attempt to running under its original owner.

        Safe to repeat: nobody else knows the token.
        """
        return bool(
            HarnessRun.objects.filter(
                id=run_id,
                owner_token=owner_token,
                status__in=_WRITABLE_STATUSES,
            ).update(status=HarnessRunStatus.RUNNING, heartbeat_at=timezone.now())
        )

    @staticmethod
    def is_current_owner(run_id: uuid.UUID, owner_token: uuid.UUID) -> bool:
        """Check whether callbacks still belong to the writable owner."""
        return HarnessRun.objects.filter(
            id=run_id,
            owner_token=owner_token,
            status__in=_WRITABLE_STATUSES,
        ).exists()

    @staticmethod
    def owns(run_id: uuid.UUID, owner_token: uuid.UUID) -> bool:
        """Whether nobody took the run over, whatever state it is in."""
        return HarnessRun.objects.filter(id=run_id, owner_token=owner_token).exists()

    @staticmethod
    def is_owner_for_finalization(run_id: uuid.UUID, owner_token: uuid.UUID) -> bool:
        """Check finalization authority, including an owner-fenced CLOSING row."""
        return HarnessRun.objects.filter(
            id=run_id,
            owner_token=owner_token,
            status__in=LIVE_RUN_STATUSES,
        ).exists()

    @staticmethod
    def touch_all(
        worker_id: uuid.UUID, owned: Mapping[uuid.UUID, uuid.UUID]
    ) -> set[uuid.UUID]:
        """Renew the runs a worker drives with one statement; return lost ones.

        *owned* maps each run to the owner token the worker writes with. Closing
        runs are not renewed: whoever cleans up may take over a stuck one.
        """
        touched = HarnessRun.objects.filter(
            id__in=owned, worker_id=worker_id, status__in=_WRITABLE_STATUSES
        ).update(heartbeat_at=timezone.now())
        if touched == len(owned):
            return set()
        tokens = dict(
            HarnessRun.objects.filter(id__in=owned).values_list("id", "owner_token")
        )
        return {
            run_id for run_id, token in owned.items() if tokens.get(run_id) != token
        }

    @staticmethod
    def count_by_worker() -> dict[uuid.UUID | None, int]:
        """Return how many live runs each worker owns (``None``: nobody)."""
        return dict(
            HarnessRun.objects.filter(status__in=LIVE_RUN_STATUSES)
            .order_by()
            .values_list("worker_id")
            .annotate(runs=Count("id"))
        )

    @staticmethod
    def set_identity_if_owner(
        run_id: uuid.UUID,
        owner_token: uuid.UUID,
        *,
        lease_id: uuid.UUID | str,
        lease_epoch: str,
    ) -> bool:
        """Persist runner lease identity before an engine process is spawned."""
        try:
            lease_uuid = uuid.UUID(str(lease_id))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("lease_id must be a UUID") from None
        epoch = (lease_epoch or "").strip()
        if not epoch or len(epoch) > 128:
            raise ValueError("lease_epoch must be 1..128 characters")
        return bool(
            HarnessRun.objects.filter(
                id=run_id,
                owner_token=owner_token,
                status__in=_WRITABLE_STATUSES,
            )
            .filter(
                Q(lease_id__isnull=True) | Q(lease_id=lease_uuid, lease_epoch=epoch)
            )
            .update(
                lease_id=lease_uuid,
                lease_epoch=epoch,
                heartbeat_at=timezone.now(),
            )
        )

    @staticmethod
    def begin_close_if_owner(run_id: uuid.UUID, owner_token: uuid.UUID) -> bool:
        """Stop the owner heartbeat and fence further writes before cleanup.

        Safe to repeat: whoever takes the run over changes the token.
        """
        return bool(
            HarnessRun.objects.filter(
                id=run_id,
                owner_token=owner_token,
                status__in=LIVE_RUN_STATUSES,
            ).update(status=HarnessRunStatus.CLOSING)
        )

    @staticmethod
    def take_for_recovery(run: HarnessRun) -> HarnessRun | None:
        """Fence the owner of a run nobody drives any more, before any cleanup.

        Rotates the token, so every later write of the former owner fails. What
        another worker was to continue from is deleted: the run ends.
        Returns None when the run changed since *run* was read: its owner lives.
        """
        token = uuid.uuid4()
        taken = HarnessRun.objects.filter(
            id=run.id,
            owner_token=run.owner_token,
            status=run.status,
            heartbeat_at=run.heartbeat_at,
        ).update(
            status=HarnessRunStatus.CLOSING,
            owner_token=token,
            worker_id=None,
            handover_status=HarnessHandoverStatus.NONE,
            handover_state_encrypted="",
        )
        return HarnessRun.objects.get(id=run.id) if taken else None

    @staticmethod
    def finish_if_owner(run_id: uuid.UUID, owner_token: uuid.UUID) -> bool:
        """End a run as its stored answer says, together with its busy session.

        Returns whether the caller still owns the run; one that ended before
        keeps its outcome, and its session may already run the next turn. An
        answer that could not be stored ends as an error here.
        """
        moment = timezone.now()
        with transaction.atomic():
            run = (
                HarnessRun.objects.select_for_update()
                .filter(id=run_id, owner_token=owner_token)
                .first()
            )
            if run is None:
                return False
            if run.status not in LIVE_RUN_STATUSES:
                return True
            answer = HarnessMessage.objects.only("finish", "error", "completed_at")
            message = answer.get(id=run.assistant_message_id)
            if message.completed_at is None:
                _end_answer(message.id, moment, finish="error", error=UNFINISHED_ERROR)
                _close_open_work(run, moment)
                message = answer.get(id=run.assistant_message_id)
            HarnessRun.objects.filter(id=run_id).update(
                status=_answered_status(message),
                heartbeat_at=moment,
                completed_at=moment,
            )
            HarnessSession.objects.filter(id=run.session_id).update(
                status=HarnessSessionStatus.IDLE, updated_at=moment
            )
            return True

    @staticmethod
    def finish_interrupted_after_cleanup(
        run_id: uuid.UUID,
        *,
        owner_token: uuid.UUID,
        error: str = INTERRUPTED_ERROR,
        now: datetime | None = None,
    ) -> bool:
        """Finalize a stale run after cleanup/no-lease expiry is proven.

        Message, open parts, and session status are repaired in the same
        transaction as the attempt state, preventing a new turn from racing
        ahead of its interruption marker.
        """
        moment = now or timezone.now()
        with transaction.atomic():
            row = (
                HarnessRun.objects.select_for_update()
                .filter(
                    id=run_id,
                    owner_token=owner_token,
                    status=HarnessRunStatus.CLOSING,
                )
                .first()
            )
            if row is None:
                return False
            message = HarnessMessage.objects.only(
                "finish", "error", "completed_at"
            ).get(id=row.assistant_message_id)
            # A native answer is complete before its run ends: a worker that died
            # in between lost nothing. An external shell still needs its cleanup.
            answered = row.harness_id == "native" and message.completed_at is not None
            HarnessRun.objects.filter(id=run_id).update(
                status=(
                    _answered_status(message)
                    if answered
                    else HarnessRunStatus.INTERRUPTED
                ),
                error="" if answered else error,
                heartbeat_at=moment,
                completed_at=moment,
            )
            if not answered:
                _end_answer(
                    row.assistant_message_id,
                    moment,
                    finish="aborted",
                    error=error,
                )
            _close_open_work(row, moment)
            ProviderTurn.objects.filter(
                assistant_message_id=row.assistant_message_id, active=True
            ).update(
                active=False,
                holder_tokens=[],
                monitor_required=False,
                completed_at=moment,
            )
            HarnessSteeringSnapshot.objects.filter(session_id=row.session_id).delete()
            RunRecoveryRepository.interrupt_unowned_descendants(
                row.session_id, at=moment, error=error
            )
            HarnessSession.objects.filter(
                id=row.session_id, status=HarnessSessionStatus.BUSY
            ).update(
                status=HarnessSessionStatus.IDLE,
                last_message_at=moment,
                updated_at=moment,
            )
            return True
