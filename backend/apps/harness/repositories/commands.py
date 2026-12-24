"""Transactional storage for durable execution commands."""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.harness.contracts.commands import (
    CommandResult,
    failure,
    parse_payload,
    parse_result,
)
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import (
    ADMISSION_COMMAND_KINDS,
    CONTROL_COMMAND_KINDS,
    EXECUTION_HEARTBEAT_TTL_SECONDS,
    HarnessCommand,
    HarnessExecutionHeartbeat,
    HarnessSteeringSnapshot,
)
from common.utils import decrypt_value, encrypt_value
from common.wake_signals import wake_signals

#: Wake signal of the execution worker: a request was queued.
QUEUED_SIGNAL = "harness-command-queued"
#: A steering queue entry as published for reconnecting clients.
SteerSnapshotEntry = dict[str, str]


def completed_signal(command_id: uuid.UUID) -> str:
    """Name the wake signal of a request's waiter: its reply is there."""
    return f"harness-command-completed:{command_id}"


def _signal(*names: str) -> None:
    """Wake the waiters of what the current transaction writes, once it commits."""
    for name in names:
        transaction.on_commit(partial(wake_signals().notify, name))


class HarnessCommandRepository:
    """Claim once and fence every completion by the execution owner's identity.

    Queued requests and replies wake their waiter in the other process.
    """

    @staticmethod
    def enqueue(
        kind: str, payload: JsonObject, session_id: uuid.UUID | None = None
    ) -> HarnessCommand:
        """Commit encrypted intent before an API request waits for execution."""
        if kind not in ADMISSION_COMMAND_KINDS | CONTROL_COMMAND_KINDS:
            raise ValueError(f"Unknown harness command: {kind}")
        payload_session = payload.get("session_id")
        if (
            session_id is not None
            and payload_session is not None
            and uuid.UUID(str(session_id)) != uuid.UUID(str(payload_session))
        ):
            raise ValueError("Command session identity does not match payload")
        command = HarnessCommand.objects.create(
            kind=kind,
            session_id=session_id or payload_session,
            payload_encrypted=encrypt_value(json.dumps(payload)),
        )
        _signal(QUEUED_SIGNAL)
        return command

    @staticmethod
    def get(command_id: uuid.UUID) -> HarnessCommand:
        """Read the request's durable state without touching the execution process."""
        return HarnessCommand.objects.get(pk=command_id)

    @staticmethod
    def withdraw(command_id: uuid.UUID) -> bool:
        """Remove a request before any execution owner claimed it.

        Returns False once the request is claimed; its owner then decides the outcome.
        """
        deleted, _ = HarnessCommand.objects.filter(
            pk=command_id, state=HarnessCommand.State.QUEUED
        ).delete()
        return deleted > 0

    @staticmethod
    def decode_payload(command: HarnessCommand) -> JsonObject:
        """Decrypt request arguments only inside the execution process."""
        return parse_payload(decrypt_value(command.payload_encrypted))

    @staticmethod
    def decode_result(command: HarnessCommand) -> CommandResult:
        """Read a result after completion; prompts and failures remain encrypted."""
        return parse_result(decrypt_value(command.result_encrypted))

    @classmethod
    def claim(
        cls, owner_id: uuid.UUID, *, allowed_kinds: Collection[str] | None = None
    ) -> HarnessCommand | None:
        """Claim the oldest request in a lane with available execution capacity."""
        waiting = HarnessCommand.objects.filter(state=HarnessCommand.State.QUEUED)
        if allowed_kinds is not None:
            waiting = waiting.filter(kind__in=allowed_kinds)
        # An idle look must not acquire SQLite's single writer reservation.
        if not waiting.exists():
            return None
        with transaction.atomic():
            queued = waiting.select_for_update()
            prior_controls = HarnessCommand.objects.filter(
                session_id=OuterRef("session_id"),
                kind__in={"abort", "delete"},
                state__in={HarnessCommand.State.QUEUED, HarnessCommand.State.CLAIMED},
            ).filter(
                Q(created_at__lt=OuterRef("created_at"))
                | Q(created_at=OuterRef("created_at"), id__lt=OuterRef("id"))
            )
            # A later start must remain queued until an earlier stop has joined
            # rollback and cleared its session stop intent. Other sessions and
            # control commands keep their reserved capacity.
            queued = queued.alias(prior_control=Exists(prior_controls)).filter(
                ~Q(kind__in=ADMISSION_COMMAND_KINDS) | Q(prior_control=False)
            )
            command = queued.order_by("created_at", "id").first()
            if command is None:
                return None
            changed = HarnessCommand.objects.filter(
                pk=command.id, state=HarnessCommand.State.QUEUED
            ).update(
                state=HarnessCommand.State.CLAIMED,
                owner_id=owner_id,
                claimed_at=timezone.now(),
            )
            if not changed:
                return None
            if command.kind in {"abort", "delete"} and command.session_id is not None:
                cls._supersede_queued_admissions(command, owner_id)
            command.refresh_from_db()
            return command

    @staticmethod
    def _supersede_queued_admissions(
        control: HarnessCommand, owner_id: uuid.UUID
    ) -> None:
        """Fence the earlier queued starts a stop bypassed, never later work."""
        earlier = Q(created_at__lt=control.created_at) | Q(
            created_at=control.created_at, id__lt=control.id
        )
        now = timezone.now()
        superseded = HarnessCommand.objects.filter(
            earlier,
            session_id=control.session_id,
            state=HarnessCommand.State.QUEUED,
            kind__in=ADMISSION_COMMAND_KINDS,
        )
        _signal(*map(completed_signal, superseded.values_list("id", flat=True)))
        superseded.update(
            state=HarnessCommand.State.COMPLETED,
            owner_id=owner_id,
            claimed_at=now,
            completed_at=now,
            payload_encrypted="",
            result_encrypted=encrypt_value(
                json.dumps(
                    failure(
                        "execution_superseded",
                        "A later stop or deletion replaced this queued request",
                    )
                )
            ),
        )

    @staticmethod
    def complete(
        command_id: uuid.UUID, owner_id: uuid.UUID, result: CommandResult
    ) -> bool:
        """Publish only while the caller still owns this exact claimed request."""
        completed = HarnessCommand.objects.filter(
            pk=command_id,
            state=HarnessCommand.State.CLAIMED,
            owner_id=owner_id,
        ).update(
            state=HarnessCommand.State.COMPLETED,
            result_encrypted=encrypt_value(json.dumps(result)),
            completed_at=timezone.now(),
            # Once effects finish there is no reason to retain a second prompt copy.
            payload_encrypted="",
        )
        if completed:
            _signal(completed_signal(command_id))
        return completed > 0

    @classmethod
    def interrupt_claimed(cls) -> int:
        """Settle crashed requests after acquiring exclusive execution ownership.

        Never replay a claimed request: effects might already exist although the
        reply was not committed. Queued requests have not had effects and survive.
        """
        rows = list(HarnessCommand.objects.filter(state=HarnessCommand.State.CLAIMED))
        return sum(
            cls.complete(
                row.id,
                row.owner_id,
                failure(
                    "execution_interrupted",
                    "Execution process restarted before completion; "
                    "inspect the conversation before retrying",
                ),
            )
            for row in rows
            if row.owner_id is not None
        )


class ExecutionHeartbeatRepository:
    """Presence of execution worker lifetimes, judged by heartbeat age."""

    @staticmethod
    def beat(owner_id: uuid.UUID) -> None:
        """Renew this lifetime's presence."""
        now = timezone.now()
        presence = HarnessExecutionHeartbeat.objects.filter(owner_id=owner_id)
        if not presence.update(beat_at=now):
            HarnessExecutionHeartbeat.objects.create(owner_id=owner_id, beat_at=now)

    @staticmethod
    def remove(owner_id: uuid.UUID) -> None:
        """Withdraw presence once this lifetime stops accepting commands."""
        HarnessExecutionHeartbeat.objects.filter(owner_id=owner_id).delete()

    @staticmethod
    def prune() -> int:
        """Delete presence left behind by lifetimes that ended without cleanup."""
        deleted, _ = HarnessExecutionHeartbeat.objects.filter(
            beat_at__lt=timezone.now()
            - timedelta(seconds=EXECUTION_HEARTBEAT_TTL_SECONDS)
        ).delete()
        return deleted

    @staticmethod
    def is_alive(owner_id: uuid.UUID | None = None) -> bool:
        """Whether a worker (or the given owner) renewed its presence recently."""
        fresh = HarnessExecutionHeartbeat.objects.filter(
            beat_at__gte=timezone.now()
            - timedelta(seconds=EXECUTION_HEARTBEAT_TTL_SECONDS)
        )
        if owner_id is not None:
            fresh = fresh.filter(owner_id=owner_id)
        return fresh.exists()


class SteeringSnapshotRepository:
    """Serve reconnect snapshots without reconstructing an execution queue."""

    @staticmethod
    def set(session_id: uuid.UUID, entries: list[SteerSnapshotEntry]) -> None:
        """Publish the authoritative owner's latest queue as an encrypted snapshot."""
        HarnessSteeringSnapshot.objects.update_or_create(
            session_id=session_id,
            defaults={"payload_encrypted": encrypt_value(json.dumps(entries))},
        )

    @staticmethod
    def get(session_id: uuid.UUID) -> list[SteerSnapshotEntry]:
        """Read the last committed queue projection for API/reconnect clients."""
        encrypted = (
            HarnessSteeringSnapshot.objects.filter(session_id=session_id)
            .values_list("payload_encrypted", flat=True)
            .first()
        )
        return json.loads(decrypt_value(encrypted)) if encrypted else []

    @staticmethod
    def clear() -> None:
        """Discard old process queues only after exclusive worker ownership."""
        HarnessSteeringSnapshot.objects.all().delete()
