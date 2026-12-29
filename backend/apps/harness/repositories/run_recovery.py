"""Harness persistence for turns whose execution worker is gone."""

from __future__ import annotations

import uuid
from datetime import datetime

from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from apps.harness.models.commands import ADMISSION_COMMAND_KINDS, HarnessCommand
from apps.harness.models.engine_runs import LIVE_RUN_STATUSES, HarnessRun
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessMessage, HarnessPart, HarnessSession
from apps.harness.permissions.models import PermissionRequest


class RunRecoveryRepository:
    """Read turn ownership and persist scoped recovery without live execution."""

    @classmethod
    def settle_unowned(cls, *, at: datetime, error: str) -> int:
        """Settle busy sessions and open answers that no run belongs to.

        A session becomes busy together with its run, so these are left over
        from the previous release (its native runs had no row) or from an
        interrupted cleanup. The locked sessions admit no run meanwhile.
        """
        open_answers = HarnessMessage.objects.filter(
            session_id=OuterRef("pk"), role="assistant", completed_at__isnull=True
        )
        in_use = HarnessSession.objects.filter(
            Q(status="busy") | Q(Exists(open_answers))
        )
        with transaction.atomic():
            locked = set(
                in_use.select_for_update(of=("self",), no_key=True).values_list(
                    "id", flat=True
                )
            )
            # A turn may have ended while this waited for its session.
            left_over = set(in_use.filter(id__in=locked).values_list("id", flat=True))
            if left_over:
                left_over -= cls._owned_session_tree()
            return cls._settle_sessions(left_over, at=at, error=error)

    @classmethod
    def release_stale_busy(cls, session_id: uuid.UUID) -> bool:
        """Idle a session that is busy without a run in its session tree.

        Returns False when a run belongs to it: then the session is really busy.
        """
        with transaction.atomic():
            session = (
                HarnessSession.objects.select_for_update(of=("self",), no_key=True)
                .filter(id=session_id)
                .first()
            )
            if session is None or session.status != "busy":
                return True
            tree = [session_id]
            # Only an external engine drives a child inside its own run.
            parent = session.parent_id if session.harness_id != "native" else None
            while parent is not None and parent not in tree:
                tree.append(parent)
                parent = (
                    HarnessSession.objects.filter(id=parent)
                    .values_list("parent_id", flat=True)
                    .first()
                )
            if HarnessRun.objects.filter(
                session_id__in=tree, status__in=LIVE_RUN_STATUSES
            ).exists():
                return False
            HarnessSession.objects.filter(id=session_id).update(status="idle")
            return True

    @staticmethod
    def _session_tree(roots: set[uuid.UUID]) -> set[uuid.UUID]:
        """Collect descendants without recursion or assumptions about depth."""
        found = set(roots)
        frontier = found
        while frontier:
            frontier = (
                set(
                    HarnessSession.objects.filter(parent_id__in=frontier).values_list(
                        "id", flat=True
                    )
                )
                - found
            )
            found.update(frontier)
        return found

    @classmethod
    def _owned_session_tree(cls) -> set[uuid.UUID]:
        roots = set(
            HarnessRun.objects.filter(status__in=LIVE_RUN_STATUSES).values_list(
                "session_id", flat=True
            )
        )
        # A native child has a run of its own. External projected children
        # belong to an ancestor's running CLI process.
        descendants = cls._session_tree(roots) - roots
        return roots | set(
            HarnessSession.objects.filter(id__in=descendants)
            .exclude(harness_id="native")
            .values_list("id", flat=True)
        )

    @classmethod
    def interrupt_unowned_descendants(
        cls, session_id: uuid.UUID, *, at: datetime, error: str
    ) -> None:
        """Settle old child projections only after their ancestor lease closes.

        An independently owned child attempt and its descendants retain their
        own runner cleanup fence.
        """
        descendants = set(
            HarnessSession.objects.filter(
                id__in=cls._session_tree({session_id}) - {session_id}
            )
            .exclude(harness_id="native")
            .values_list("id", flat=True)
        )
        cls._settle_sessions(
            descendants - cls._owned_session_tree(), at=at, error=error
        )

    @classmethod
    def _settle_sessions(
        cls, session_ids: set[uuid.UUID], *, at: datetime, error: str
    ) -> int:
        messages = list(
            HarnessMessage.objects.filter(
                session_id__in=session_ids,
                role="assistant",
                completed_at__isnull=True,
            ).values_list("id", flat=True)
        )
        HarnessMessage.objects.filter(id__in=messages).update(
            finish="aborted", error=error, completed_at=at
        )
        HarnessPart.objects.filter(
            message_id__in=messages, state__in=("pending", "running")
        ).update(state="error", updated_at=at)
        cls.reject_pending_inputs(session_ids, at=at)
        HarnessSession.objects.filter(id__in=session_ids, status="busy").update(
            status="idle", updated_at=at
        )
        ProviderTurn.objects.filter(
            active=True, assistant_message__session_id__in=session_ids
        ).update(
            active=False,
            holder_tokens=[],
            monitor_required=False,
            completed_at=at,
        )
        return len(messages)

    @staticmethod
    def awaits_admission(session_id: uuid.UUID) -> bool:
        """Whether a start of the session is queued or being carried out."""
        return (
            HarnessCommand.objects.filter(
                session_id=session_id, kind__in=ADMISSION_COMMAND_KINDS
            )
            .exclude(state=HarnessCommand.State.COMPLETED)
            .exists()
        )

    @staticmethod
    def first_assistant(session_id: uuid.UUID) -> HarnessMessage | None:
        """Find the first admitted assistant when its ledger link was not saved."""
        return (
            HarnessMessage.objects.filter(session_id=session_id, role="assistant")
            .order_by("position", "created_at")
            .first()
        )

    @staticmethod
    def reject_pending_inputs(
        session_ids: set[uuid.UUID],
        *,
        at: datetime,
        message_id: uuid.UUID | None = None,
    ) -> None:
        """Reject pending gates in the supplied sessions, optionally for one turn."""
        filters: dict[str, object] = {
            "session_id__in": session_ids,
            "status": "pending",
        }
        if message_id is not None:
            filters["message_id"] = message_id
        PermissionRequest.objects.filter(**filters).update(
            status="rejected", resolved_at=at
        )
        QuestionRequest.objects.filter(**filters).update(
            status="rejected", resolved_at=at
        )
