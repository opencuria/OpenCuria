"""The execution workers of this installation: who is active and who superseded whom.

Several workers live at once while a release is replaced. Exactly one is active;
the state changes only here, serialized for the whole table, and a claim locks
its worker's row, so no worker admits work after it was replaced.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime, timedelta
from functools import partial

from django.db import connection, models, transaction
from django.db.models import Max
from django.utils import timezone

from apps.harness.contracts.workers import (
    NoSuchWorkerError,
    WorkerIdentity,
    database_client_name,
)
from apps.harness.models.commands import (
    EXECUTION_DEAD_AFTER_SECONDS,
    EXECUTION_HEARTBEAT_TTL_SECONDS,
    ExecutionWorkerState,
    HarnessCommand,
    HarnessExecutionHeartbeat,
    HarnessExecutionRelease,
)
from common.wake_signals import wake_signals

#: Wake signal of every execution worker: a worker's state changed.
WORKERS_SIGNAL = "harness-execution-workers"
#: PostgreSQL advisory lock serializing changes of the workers' states.
_ACTIVATION_LOCK = 7_396_102_482


def _changed() -> None:
    transaction.on_commit(partial(wake_signals().notify, WORKERS_SIGNAL))


def _serialize() -> None:
    """Let one transaction at a time change several workers."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_ACTIVATION_LOCK])


def _alive_since(now: datetime, seconds: float) -> datetime:
    return now - timedelta(seconds=seconds)


class ExecutionWorkerRepository:
    """Presence and state of the execution workers."""

    @classmethod
    def join(cls, worker: WorkerIdentity) -> str:
        """Add a worker that is ready for work; return the state it got.

        It becomes the active one and every other active worker drains, unless
        a live worker of a release that superseded this one is active: then it
        stands by, so a restarted container never takes the work back.
        """
        with transaction.atomic():
            _serialize()
            now = timezone.now()
            row = HarnessExecutionHeartbeat(
                owner_id=worker.owner_id,
                beat_at=now,
                release=worker.release,
                version=worker.version,
                state=ExecutionWorkerState.STANDBY,
                started_at=now,
            )
            row.save(force_insert=True)
            if cls._superseded(worker, now):
                return ExecutionWorkerState.STANDBY.value
            cls._activate(row, now)
            return ExecutionWorkerState.ACTIVE.value

    @classmethod
    def take_over(cls, owner_id: uuid.UUID) -> bool:
        """Make a worker active because the active one stopped or is dead.

        Its release then supersedes the one that died, which stands by when it
        returns: two releases never take the work from each other in turns. One
        that stopped in order takes it back when it starts again.
        """
        with transaction.atomic():
            _serialize()
            now = timezone.now()
            row = HarnessExecutionHeartbeat.objects.filter(owner_id=owner_id).first()
            if row is None or cls._active_since(cls._not_dead(now)).exists():
                return False
            if HarnessExecutionHeartbeat.objects.filter(
                state=ExecutionWorkerState.ACTIVE
            ).exists():
                cls._supersede_all(row.release)
            cls._activate(row, now)
            return True

    @classmethod
    def activate(cls, target: str) -> HarnessExecutionHeartbeat:
        """Make the worker *target* (owner, release or version) active.

        The installer's rollback: its release supersedes every other from now on.

        Raises:
            NoSuchWorkerError: When no live worker matches.
        """
        with transaction.atomic():
            _serialize()
            now = timezone.now()
            rows = HarnessExecutionHeartbeat.objects.filter(
                started_at__isnull=False,
                beat_at__gte=_alive_since(now, EXECUTION_HEARTBEAT_TTL_SECONDS),
            ).order_by("-started_at")
            row = next(
                (
                    row
                    for row in rows
                    if target in {str(row.owner_id), row.release, row.version}
                ),
                None,
            )
            if row is None:
                raise NoSuchWorkerError(f"No live execution worker matches '{target}'")
            cls._supersede_all(row.release)
            cls._activate(row, now)
            return row

    @staticmethod
    def _not_dead(now: datetime) -> datetime:
        return _alive_since(now, EXECUTION_DEAD_AFTER_SECONDS)

    @staticmethod
    def _active_since(beat_at: datetime) -> models.QuerySet[HarnessExecutionHeartbeat]:
        return HarnessExecutionHeartbeat.objects.filter(
            state=ExecutionWorkerState.ACTIVE, beat_at__gte=beat_at
        )

    @classmethod
    def _superseded(cls, worker: WorkerIdentity, now: datetime) -> bool:
        """Whether a live active worker keeps *worker* from becoming active."""
        ranks = dict(HarnessExecutionRelease.objects.values_list("release", "rank"))
        own = ranks.get(worker.release)
        for row in cls._active_since(cls._not_dead(now)):
            if row.started_at is None:
                # LEGACY(worker-without-ownership): a worker of the previous release
                # neither drains nor checks who owns a run. Wait until it ended.
                return True
            if own is not None and ranks.get(row.release, 0) > own:
                return True
        return False

    @staticmethod
    def _supersede_all(release: str) -> None:
        """Rank *release* above every other one."""
        others = HarnessExecutionRelease.objects.exclude(pk=release)
        top = others.aggregate(top=Max("rank"))["top"] or 0
        if not HarnessExecutionRelease.objects.filter(
            pk=release, rank__gt=top
        ).exists():
            HarnessExecutionRelease.objects.update_or_create(
                release=release, defaults={"rank": top + 1}
            )

    @classmethod
    def _activate(cls, row: HarnessExecutionHeartbeat, now: datetime) -> None:
        if not HarnessExecutionRelease.objects.filter(pk=row.release).exists():
            # A release that is active for the first time supersedes all others.
            cls._supersede_all(row.release)
        others = HarnessExecutionHeartbeat.objects.exclude(owner_id=row.owner_id)
        # A pause outlives the worker it was asked of.
        paused_until = others.aggregate(until=Max("paused_until"))["until"]
        others.filter(state=ExecutionWorkerState.ACTIVE).update(
            state=ExecutionWorkerState.DRAINING, draining_since=now
        )
        HarnessExecutionHeartbeat.objects.filter(owner_id=row.owner_id).update(
            state=ExecutionWorkerState.ACTIVE,
            draining_since=None,
            paused_until=row.paused_until or paused_until,
        )
        row.refresh_from_db()
        _changed()

    @staticmethod
    def beat(worker: WorkerIdentity) -> bool:
        """Renew the worker's presence; return whether it was still known.

        A worker whose row is gone was declared dead while it could not beat:
        what it owned was taken over. It comes back to end, never as the active
        one.
        """
        now = timezone.now()
        presence = HarnessExecutionHeartbeat.objects.filter(owner_id=worker.owner_id)
        if presence.update(beat_at=now):
            return True
        HarnessExecutionHeartbeat.objects.create(
            owner_id=worker.owner_id,
            beat_at=now,
            release=worker.release,
            version=worker.version,
            state=ExecutionWorkerState.DRAINING,
            started_at=now,
            draining_since=now,
        )
        return False

    @staticmethod
    def list_all() -> list[HarnessExecutionHeartbeat]:
        """Return every known worker, the oldest first."""
        return list(HarnessExecutionHeartbeat.objects.order_by("started_at"))

    @staticmethod
    def drain(owner_id: uuid.UUID) -> None:
        """Take no more work: the worker is stopping."""
        drained = HarnessExecutionHeartbeat.objects.filter(
            owner_id=owner_id, state=ExecutionWorkerState.ACTIVE
        ).update(state=ExecutionWorkerState.DRAINING, draining_since=timezone.now())
        if drained:
            _changed()

    @staticmethod
    def leave_drained(owner_id: uuid.UUID) -> bool:
        """End a drained worker, unless it got work or became active meanwhile."""
        with transaction.atomic():
            _serialize()
            # The lock keeps claims out until the row is gone.
            worker = (
                HarnessExecutionHeartbeat.objects.select_for_update()
                .filter(owner_id=owner_id, state=ExecutionWorkerState.DRAINING)
                .first()
            )
            if worker is None:
                return False
            unanswered = HarnessCommand.objects.filter(
                owner_id=owner_id, state=HarnessCommand.State.CLAIMED
            )
            if unanswered.exists():
                return False
            worker.delete()
            return True

    @staticmethod
    def leave(owner_id: uuid.UUID) -> None:
        """Remove a worker that ends; what it still owns is anybody's now."""
        HarnessExecutionHeartbeat.objects.filter(owner_id=owner_id).delete()

    @classmethod
    def give_up(cls, owner_ids: Collection[uuid.UUID]) -> int:
        """Remove workers found dead, unless they came back meanwhile.

        From then on what they owned is ownerless. One that wakes up later
        finds its row gone (:meth:`beat`) and only ends.
        """
        with transaction.atomic():
            _serialize()
            given_up, _ = HarnessExecutionHeartbeat.objects.filter(
                owner_id__in=owner_ids, beat_at__lt=cls._not_dead(timezone.now())
            ).delete()
        return given_up

    @staticmethod
    def disconnect(owner_ids: Collection[uuid.UUID]) -> None:
        """End the database connections of dead workers.

        A frozen process keeps the locks of the transaction it stopped in and
        the scheduler's lease; whoever takes over would wait for them forever.
        """
        if not owner_ids:
            return
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE application_name = ANY(%s) AND pid <> pg_backend_pid()",
                [[database_client_name(owner_id) for owner_id in owner_ids]],
            )

    @staticmethod
    def pause(seconds: float) -> None:
        """Admit nothing for *seconds*; a forgotten pause ends by itself."""
        with transaction.atomic():
            _serialize()
            HarnessExecutionHeartbeat.objects.exclude(
                state=ExecutionWorkerState.STANDBY
            ).update(paused_until=timezone.now() + timedelta(seconds=seconds))
            _changed()

    @staticmethod
    def resume() -> None:
        """Admit work again."""
        with transaction.atomic():
            _serialize()
            HarnessExecutionHeartbeat.objects.update(paused_until=None)
            _changed()

    @classmethod
    def is_alive(cls, owner_id: uuid.UUID | None = None) -> bool:
        """Whether *owner_id*, or without it the active worker, beat recently."""
        present = _alive_since(timezone.now(), EXECUTION_HEARTBEAT_TTL_SECONDS)
        if owner_id is None:
            return cls._active_since(present).exists()
        return HarnessExecutionHeartbeat.objects.filter(
            owner_id=owner_id, beat_at__gte=present
        ).exists()
