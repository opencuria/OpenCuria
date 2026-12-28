"""Transactional storage for durable execution commands."""

from __future__ import annotations

import json
import uuid
from collections.abc import Collection
from datetime import timedelta
from enum import Enum
from functools import partial

import structlog
from cryptography.fernet import InvalidToken
from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from apps.harness.contracts.commands import (
    FAILED_CODE,
    INTERRUPTED_CODE,
    CommandError,
    CommandFailed,
    CommandResult,
    failure,
    parse_payload,
    parse_result,
)
from apps.harness.contracts.left_messages import (
    LEFT_MESSAGE_KEPT_FOR,
    is_left,
    next_request,
)
from apps.harness.contracts.steering import (
    NO_ACTIVE_RUN_CODE,
    STEER_QUEUE_FULL_CODE,
)
from apps.harness.json_types import JsonObject
from apps.harness.models.commands import (
    ADMISSION_COMMAND_KINDS,
    CONTROL_COMMAND_KINDS,
    ExecutionWorkerState,
    HarnessCommand,
    HarnessExecutionHeartbeat,
    HarnessSteeringSnapshot,
)
from apps.harness.models.engine_runs import LIVE_RUN_STATUSES, HarnessRun
from apps.harness.models.sessions import (
    HarnessMessage,
    HarnessPart,
    HarnessPartType,
    HarnessSession,
)
from apps.harness.repositories.execution_workers import ExecutionWorkerRepository
from common.utils import decrypt_value, encrypt_value
from common.wake_signals import wake_signals
from common.write_fence import fenced_write

log = structlog.get_logger(__name__)

#: Wake signal of the execution worker: a request was queued.
QUEUED_SIGNAL = "harness-command-queued"
#: How long a completed request stays, for whoever looks into a failure. A client
#: repeats a message under its id for minutes only.
COMPLETED_KEPT_FOR = timedelta(days=14)
_FORGOTTEN_AT_ONCE = 1000
#: Refusals of a message, which change nothing: the chat works already (the code of
#: a plain ``ConflictError``), it has no turn to steer, or that takes no more.
_REFUSAL_CODES = frozenset({"conflict", NO_ACTIVE_RUN_CODE, STEER_QUEUE_FULL_CODE})
#: A steering queue entry as published for reconnecting clients.
SteerSnapshotEntry = dict[str, str]


def completed_signal(command_id: uuid.UUID) -> str:
    """Name the wake signal of a request's waiter: its reply is there."""
    return f"harness-command-completed:{command_id}"


def _signal(*names: str) -> None:
    """Wake the waiters of what the current transaction writes, once it commits."""
    for name in names:
        transaction.on_commit(partial(wake_signals().notify, name))


def _new_command(
    kind: str, payload: JsonObject, session_id: uuid.UUID | None
) -> HarnessCommand:
    """Return an unsaved request with an encrypted payload."""
    if kind not in ADMISSION_COMMAND_KINDS | CONTROL_COMMAND_KINDS:
        raise ValueError(f"Unknown harness command: {kind}")
    named = payload.get("session_id")
    payload_session = uuid.UUID(str(named)) if named else None
    if session_id and payload_session and session_id != payload_session:
        raise ValueError("Command session identity does not match payload")
    return HarnessCommand(
        kind=kind,
        session_id=session_id or payload_session,
        payload_encrypted=encrypt_value(json.dumps(payload)),
    )


class MessageState(Enum):
    """What became of a message a client sent under an id of its own."""

    #: No request has it: never sent, or refused or failed without effect.
    FREE = "free"
    #: Its request has no answer yet.
    ON_ITS_WAY = "on_its_way"
    #: The chat has it, or its author withdrew it.
    ARRIVED = "arrived"
    #: A stop or the end of a worker cut it off, and the chat does not show it.
    CUT_OFF = "cut_off"


class HarnessCommandRepository:
    """Claim once and fence every completion by the execution owner's identity.

    Queued requests and replies wake their waiter in the other process.
    """

    @staticmethod
    def enqueue(
        kind: str, payload: JsonObject, session_id: uuid.UUID | None = None
    ) -> HarnessCommand:
        """Commit encrypted intent before an API request waits for execution."""
        command = _new_command(kind, payload, session_id)
        command.save(force_insert=True)
        _signal(QUEUED_SIGNAL)
        return command

    @classmethod
    def enqueue_message(
        cls,
        kind: str,
        payload: JsonObject,
        session_id: uuid.UUID,
        client_message_id: uuid.UUID,
    ) -> HarnessCommand:
        """Queue a client's message once; a repeat gets the request that took it.

        A request that ended without the message in the chat gives the id back.
        """
        while True:
            earlier = cls._message_request(session_id, client_message_id)
            if earlier is not None:
                if not cls._came_to_nothing(earlier):
                    return earlier
                cls._give_id_back(earlier)
            command = _new_command(kind, payload, session_id)
            command.client_message_id = client_message_id
            # Of two requests at once one is stored; the other finds it.
            HarnessCommand.objects.bulk_create([command], ignore_conflicts=True)
            if HarnessCommand.objects.filter(pk=command.pk).exists():
                _signal(QUEUED_SIGNAL)
                return command

    @classmethod
    def is_message_taken(
        cls, session_id: uuid.UUID, client_message_id: uuid.UUID
    ) -> bool:
        """Whether a request carries or carried this message of a client."""
        state = cls.message_state(session_id, client_message_id)
        return state is not MessageState.FREE

    @classmethod
    def message_state(
        cls, session_id: uuid.UUID, client_message_id: uuid.UUID
    ) -> MessageState:
        """Tell what became of this message of a client."""
        request = cls._message_request(session_id, client_message_id)
        if request is None or cls._came_to_nothing(request):
            return MessageState.FREE
        if request.state != HarnessCommand.State.COMPLETED:
            return MessageState.ON_ITS_WAY
        if cls.decode_result(request)["ok"] is True or cls._is_shown(
            session_id, client_message_id
        ):
            return MessageState.ARRIVED
        return MessageState.CUT_OFF

    @staticmethod
    def _is_shown(session_id: uuid.UUID, client_message_id: uuid.UUID) -> bool:
        """Whether the chat has the message, as a prompt or inside of a turn."""
        chosen = [str(client_message_id)]
        return (
            HarnessMessage.objects.filter(
                session_id=session_id, client_message_ids__contains=chosen
            ).exists()
            or HarnessPart.objects.filter(
                message__session_id=session_id,
                type=HarnessPartType.STEER,
                meta__client_message_ids__contains=chosen,
            ).exists()
        )

    @classmethod
    def release_failed(
        cls, session_id: uuid.UUID, client_message_id: uuid.UUID
    ) -> None:
        """Give a failed message its id back: its author saw that and sends it again."""
        request = cls._message_request(session_id, client_message_id)
        if (
            request is not None
            and request.state == HarnessCommand.State.COMPLETED
            and cls.decode_result(request)["ok"] is False
        ):
            cls._give_id_back(request)

    @staticmethod
    def use_up(session_id: uuid.UUID, client_message_id: uuid.UUID) -> None:
        """Let no request carry this message any more: its author withdrew it."""
        HarnessCommand.objects.filter(
            session_id=session_id, client_message_id=client_message_id
        ).update(client_message_id=None)
        now = timezone.now()
        HarnessCommand.objects.create(
            kind="withdraw",
            session_id=session_id,
            client_message_id=client_message_id,
            state=HarnessCommand.State.COMPLETED,
            owner_id=uuid.uuid4(),  # No worker had a part in it.
            claimed_at=now,
            completed_at=now,
            result_encrypted=encrypt_value(json.dumps({"ok": True, "value": None})),
        )

    @staticmethod
    def _give_id_back(command: HarnessCommand) -> None:
        """Let another request carry the message this one did not deliver."""
        HarnessCommand.objects.filter(pk=command.pk).update(client_message_id=None)

    @staticmethod
    def _message_request(
        session_id: uuid.UUID, client_message_id: uuid.UUID
    ) -> HarnessCommand | None:
        return HarnessCommand.objects.filter(
            session_id=session_id, client_message_id=client_message_id
        ).first()

    @classmethod
    def _came_to_nothing(cls, command: HarnessCommand) -> bool:
        """Whether a request can be made again without taking effect twice.

        A message was refused, or its worker failed or died before it stored the
        message. What a later stop ended stays ended, and nobody knows whether a
        run took a steer unless its worker told so. Any other request changes what
        it names once at most.
        """
        if command.state != HarnessCommand.State.COMPLETED:
            return False
        result = cls.decode_result(command)
        if result["ok"] is True:
            return False
        if command.kind not in ADMISSION_COMMAND_KINDS | {"steer"}:
            return True
        error = result["error"]
        if error["code"] not in _REFUSAL_CODES and cls._was_stopped(command, error):
            return False
        return cls._left_no_message(command, error)

    @staticmethod
    def _was_stopped(command: HarnessCommand, error: CommandError) -> bool:
        """Whether the user stopped or deleted the chat after this request."""
        stops = HarnessCommand.objects.filter(
            session_id=command.session_id,
            kind__in={"abort", "delete"},
            created_at__gt=command.created_at,
        )
        if error["code"] == FAILED_CODE and command.completed_at is not None:
            # What had failed by then was over: a stop ended something else.
            stops = stops.filter(created_at__lte=command.completed_at)
        return stops.exists()

    @classmethod
    def _left_no_message(cls, command: HarnessCommand, error: CommandError) -> bool:
        """Whether the message of a request that failed is not in the chat."""
        if error["code"] in _REFUSAL_CODES:
            return True
        if command.kind not in ADMISSION_COMMAND_KINDS:
            return error.get("undelivered", False)
        stored = HarnessMessage.objects.filter(session_id=command.session_id)
        chosen = cls._carried_ids(command)
        if chosen:
            return not stored.filter(client_message_ids__contains=chosen).exists()
        ended = command.completed_at or timezone.now()
        return not stored.filter(created_at__range=(command.claimed_at, ended)).exists()

    @classmethod
    def _carried_ids(cls, command: HarnessCommand) -> list[str]:
        """Return the ids the message of a start or an edit has in the chat."""
        if command.payload_encrypted:
            options = cls.decode_payload(command).get("options")
            chosen = (
                options.get("client_message_ids") if isinstance(options, dict) else None
            )
            return [str(one) for one in chosen] if isinstance(chosen, list) else []
        # A completed request has only the id it was sent under.
        return [str(command.client_message_id)] if command.client_message_id else []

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
        """Claim the oldest request this worker may execute.

        Only the active worker admits runs. A control command belongs to the
        worker that owns its session's run, without one to the active worker.
        """
        waiting = HarnessCommand.objects.filter(state=HarnessCommand.State.QUEUED)
        if allowed_kinds is not None:
            waiting = waiting.filter(kind__in=allowed_kinds)
        # An idle look costs one read: no transaction and no row locks.
        if not waiting.exists():
            return None
        with transaction.atomic():
            now = timezone.now()
            # Whoever replaces this worker waits for the row: a claim commits
            # before the replacement or sees it.
            worker = (
                HarnessExecutionHeartbeat.objects.select_for_update(no_key=True)
                .filter(owner_id=owner_id)
                .first()
            )
            if worker is None or worker.state == ExecutionWorkerState.STANDBY.value:
                return None
            active = worker.state == ExecutionWorkerState.ACTIVE.value
            paused = worker.paused_until is not None and worker.paused_until > now
            if not active or paused:
                waiting = waiting.exclude(kind__in=ADMISSION_COMMAND_KINDS)
            command_id = cls._next_for(waiting, owner_id, active=active)
            if command_id is None:
                return None
            changed = HarnessCommand.objects.filter(
                pk=command_id, state=HarnessCommand.State.QUEUED
            ).update(
                state=HarnessCommand.State.CLAIMED, owner_id=owner_id, claimed_at=now
            )
            if not changed:
                return None
            command = HarnessCommand.objects.get(pk=command_id)
            if command.kind in {"abort", "delete"} and command.session_id is not None:
                cls._supersede_queued_admissions(command, owner_id)
            return command

    @classmethod
    def _next_for(
        cls, waiting: QuerySet[HarnessCommand], owner_id: uuid.UUID, *, active: bool
    ) -> uuid.UUID | None:
        """Return the oldest of *waiting* that belongs to the worker *owner_id*."""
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
        rows = list(
            waiting.alias(prior_control=Exists(prior_controls))
            .filter(~Q(kind__in=ADMISSION_COMMAND_KINDS) | Q(prior_control=False))
            .order_by("created_at", "id")
            .values_list("id", "kind", "session_id")
        )
        owners = cls._session_owners(
            {
                session_id
                for _, kind, session_id in rows
                if kind in CONTROL_COMMAND_KINDS and session_id is not None
            }
        )
        for command_id, kind, session_id in rows:
            if kind in ADMISSION_COMMAND_KINDS:
                return command_id
            owner = owners.get(session_id)
            if owner == owner_id or (owner is None and active):
                return command_id
        return None

    @staticmethod
    def _session_owners(session_ids: set[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
        """Return the worker each session's run belongs to, of those that have one.

        A subagent's session belongs to the worker of its nearest running
        ancestor. A run that is being admitted counts like a run; the run of a
        worker that ended or was declared dead does not.
        """
        parents: dict[uuid.UUID, uuid.UUID | None] = {}
        frontier = session_ids
        while frontier:
            found = dict(
                HarnessSession.objects.filter(id__in=frontier).values_list(
                    "id", "parent_id"
                )
            )
            parents.update(found)
            frontier = {parent for parent in found.values() if parent} - set(parents)
        if not parents:
            return {}
        workers = set(
            HarnessExecutionHeartbeat.objects.values_list("owner_id", flat=True)
        )
        running = {
            session_id: worker_id
            for session_id, worker_id in (
                *HarnessCommand.objects.filter(
                    state=HarnessCommand.State.CLAIMED,
                    kind__in=ADMISSION_COMMAND_KINDS,
                    session_id__in=parents,
                ).values_list("session_id", "owner_id"),
                *HarnessRun.objects.filter(
                    status__in=LIVE_RUN_STATUSES, session_id__in=parents
                ).values_list("session_id", "worker_id"),
            )
            if worker_id in workers
        }
        owners: dict[uuid.UUID, uuid.UUID] = {}
        for session_id in session_ids:
            cursor: uuid.UUID | None = session_id
            while cursor is not None and cursor not in running:
                cursor = parents.get(cursor)
            if cursor is not None:
                owners[session_id] = running[cursor]
        return owners

    @classmethod
    def can_be_served(cls, command: HarnessCommand) -> bool:
        """Whether a live worker will claim this queued request."""
        if ExecutionWorkerRepository.is_alive():
            return True
        if command.kind in ADMISSION_COMMAND_KINDS or command.session_id is None:
            return False
        owner = cls._session_owners({command.session_id}).get(command.session_id)
        return owner is not None and ExecutionWorkerRepository.is_alive(owner)

    @classmethod
    def belongs_to(cls, command: HarnessCommand, owner_id: uuid.UUID) -> bool:
        """Whether the control *command* is still the worker *owner_id*'s to run."""
        owner = (
            cls._session_owners({command.session_id}).get(command.session_id)
            if command.session_id is not None
            else None
        )
        if owner is not None:
            return owner == owner_id
        return HarnessExecutionHeartbeat.objects.filter(
            owner_id=owner_id, state=ExecutionWorkerState.ACTIVE
        ).exists()

    @staticmethod
    def put_back(command_id: uuid.UUID, owner_id: uuid.UUID) -> bool:
        """Return a claimed request without effects to the queue.

        Its claimant found that the session's run belongs to another worker.
        """
        returned = HarnessCommand.objects.filter(
            pk=command_id, state=HarnessCommand.State.CLAIMED, owner_id=owner_id
        ).update(state=HarnessCommand.State.QUEUED, owner_id=None, claimed_at=None)
        if returned:
            _signal(QUEUED_SIGNAL)
        return returned > 0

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
    def settle(cls, command: HarnessCommand, result: CommandResult) -> bool:
        """Publish the outcome of a request its claimant still owns.

        A message nobody waits for goes on as its next request instead, unless a
        stop ended it or the chat shows it.
        """
        if command.owner_id is None:
            return False
        if result["ok"] is False:
            # A repetition must not touch what the same worker has claimed since.
            if not cls._claimed(command).exists():
                return False
            following = cls._following(command, result)
            if following is not None:
                return cls._replace(command, *following)
        return cls.complete(command.id, command.owner_id, result)

    @staticmethod
    def _claimed(command: HarnessCommand) -> QuerySet[HarnessCommand]:
        """Find the request while this very claim of it is in progress."""
        return HarnessCommand.objects.filter(
            pk=command.pk,
            state=HarnessCommand.State.CLAIMED,
            owner_id=command.owner_id,
            claimed_at=command.claimed_at,
        )

    @classmethod
    def _following(
        cls, command: HarnessCommand, failed: CommandFailed
    ) -> tuple[str, JsonObject] | None:
        """Return the kind and payload with which a left message goes on."""
        code = failed["error"]["code"]
        try:
            payload = cls.decode_payload(command)
        except (InvalidToken, ValueError):
            return None  # Unreadable, which is what the request failed for.
        following = next_request(command.kind, payload, code)
        if following is None:
            if is_left(payload):
                log.warning(
                    "harness_left_message_ended",
                    command_id=str(command.id),
                    session_id=str(command.session_id),
                    code=code,
                )
            return None
        if cls._was_stopped(command, failed["error"]) or not cls._left_no_message(
            command, failed["error"]
        ):
            return None
        if command.created_at < timezone.now() - LEFT_MESSAGE_KEPT_FOR:
            log.error(
                "harness_left_message_given_up",
                command_id=str(command.id),
                session_id=str(command.session_id),
                code=code,
            )
            return None
        return following

    @classmethod
    def _replace(cls, command: HarnessCommand, kind: str, payload: JsonObject) -> bool:
        """Queue a claimed request as another one, in its old place."""
        replaced = cls._claimed(command).update(
            kind=kind,
            payload_encrypted=encrypt_value(json.dumps(payload)),
            state=HarnessCommand.State.QUEUED,
            owner_id=None,
            claimed_at=None,
        )
        if replaced:
            _signal(QUEUED_SIGNAL)
        return replaced > 0

    @classmethod
    def interrupt_claimed(cls) -> int:
        """Settle the requests of workers that ended or were given up.

        Never replay a claimed request: effects might already exist although the
        reply was not committed. Queued requests have not had effects and survive,
        and so do left messages the chat does not show.
        """
        present = HarnessExecutionHeartbeat.objects.filter(
            owner_id=OuterRef("owner_id")
        )
        rows = HarnessCommand.objects.filter(
            ~Exists(present), state=HarnessCommand.State.CLAIMED
        )
        return sum(
            cls.settle(
                row,
                failure(
                    INTERRUPTED_CODE,
                    "Execution process restarted before completion; "
                    "inspect the conversation before retrying",
                ),
            )
            for row in list(rows)
        )

    @staticmethod
    def forget_completed() -> int:
        """Delete some of the requests completed long ago; return how many.

        The oldest go first: a stop stays as long as the messages it ended.
        """
        old = HarnessCommand.objects.filter(
            state=HarnessCommand.State.COMPLETED,
            created_at__lt=timezone.now() - COMPLETED_KEPT_FOR,
        ).order_by("created_at")
        ids = list(old.values_list("pk", flat=True)[:_FORGOTTEN_AT_ONCE])
        deleted, _ = HarnessCommand.objects.filter(pk__in=ids).delete()
        return deleted


class SteeringSnapshotRepository:
    """Serve reconnect snapshots without reconstructing an execution queue."""

    @staticmethod
    @fenced_write()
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
    def clear_unowned() -> None:
        """Discard the queues of sessions without a run: their owner is gone."""
        live = HarnessRun.objects.filter(
            session_id=OuterRef("session_id"), status__in=LIVE_RUN_STATUSES
        )
        HarnessSteeringSnapshot.objects.filter(~Exists(live)).delete()
