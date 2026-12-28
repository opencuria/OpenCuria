"""Messages a user schedules for a conversation, and their delivery.

A scheduled message is sent exactly like a message typed at its send time: it
starts a new turn when the conversation is idle and steers the running turn
otherwise. The execution worker's scheduler delivers due messages; "send now"
delivers from the API process through the same harness facade, so both paths
share :meth:`ScheduledMessageService.deliver`.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn, Protocol, Unpack

import structlog
from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from apps.harness.contracts.commands import (
    INTERRUPTED_CODE,
    MESSAGE_ALREADY_SENT_CODE,
)
from apps.harness.contracts.runs import StartRunOptions
from apps.harness.contracts.steering import MAX_STEER_CHARS, NO_ACTIVE_RUN_CODE
from apps.harness.models.scheduled_messages import HarnessScheduledMessage
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.commands import HarnessCommandRepository, MessageState
from apps.harness.repositories.scheduled_messages import (
    RunOptions,
    ScheduledMessageChanges,
    ScheduledMessageRepository,
)
from apps.harness.sessions.access import SessionAccessService
from apps.harness.sessions.conversations import ConversationService
from apps.harness.sessions.settings import SessionSettingsService
from common import realtime
from common.exceptions import (
    ConflictError,
    NotFoundError,
    ServiceError,
    ServiceUnavailableError,
)
from common.generated import realtime_frontend as frontend_events

log = structlog.get_logger(__name__)

FRONTEND_EVENT_SCHEDULED_MESSAGES = frontend_events.HARNESS_SCHEDULED_MESSAGES

#: Upper bound for messages waiting in one conversation.
MAX_SCHEDULED_PER_SESSION = 20

#: How far ahead a message may be scheduled.
MAX_SCHEDULE_AHEAD = timedelta(days=366)

#: A delivery fenced longer than this lost its owner (process restart).
STALE_DELIVERY_AFTER = timedelta(minutes=15)

INTERRUPTED_ERROR = "Sending was interrupted. Check the chat before sending it again."

EmitFn = Callable[
    [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
]


class HarnessDelivery(Protocol):
    """The harness operations a delivery needs (local or remote facade)."""

    def for_message(self, _client_message_id: uuid.UUID, /) -> HarnessDelivery:
        """Return the facade that sends this message, once at most."""
        ...

    def is_message_taken(self, _session_id: uuid.UUID, /) -> bool:
        """Whether the message of :meth:`for_message` was sent before."""
        ...

    def is_running(self, session_id: uuid.UUID) -> bool:
        """Return whether *session_id* has a running turn."""
        ...

    async def steer_run(
        self,
        session: HarnessSession,
        prompt: str,
        *,
        user_id: int | None = None,
        skill_ids: list[str] | None = None,
    ) -> object:
        """Queue *prompt* into the running turn."""
        ...

    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions,
    ) -> object:
        """Start a turn with *prompt*."""
        ...


class RunSettings(Protocol):
    """Run options a delivery applies like a regular follow-up does."""

    def set_mode(self, session_id: uuid.UUID, mode: str) -> HarnessSession:
        """Persist the session's mode."""
        ...

    def set_model(self, session_id: uuid.UUID, model: str) -> HarnessSession:
        """Persist the session's model."""
        ...

    def set_reasoning_effort(
        self, session_id: uuid.UUID, reasoning_effort: str
    ) -> HarnessSession:
        """Persist the session's reasoning effort."""
        ...


@dataclass(frozen=True)
class ScheduledDraft:
    """A message to schedule and the run options it is sent with."""

    prompt: str
    send_at: datetime
    mode: str = ""
    model: str = ""
    reasoning_effort: str = ""
    skill_ids: list[str] | None = None
    #: The client's own id of the message; a repeat with it schedules nothing twice.
    client_message_id: uuid.UUID | None = None


def scheduled_message_payload(
    row: HarnessScheduledMessage,
) -> frontend_events.HarnessScheduledMessage:
    """Return the wire shape shared by REST, timeline and Socket.IO."""
    status = row.status
    if status not in ("pending", "sending", "failed"):
        raise ValueError(f"Unknown scheduled message status {status!r}")
    return {
        "id": str(row.id),
        "session_id": str(row.session_id),
        "content": row.prompt,
        "send_at": row.send_at.isoformat(),
        "status": status,
        "error": row.error or "",
        "skill_ids": [str(skill_id) for skill_id in (row.skill_ids or [])],
        "client_message_ids": (
            [str(row.client_message_id)] if row.client_message_id else []
        ),
        "created_at": row.created_at.isoformat(),
    }


def _moment(value: datetime) -> datetime:
    """Return a given send time as it is stored: aware, in whole seconds."""
    moment = value if timezone.is_aware(value) else timezone.make_aware(value, UTC)
    return moment.replace(microsecond=0)


def _consume_outcome(task: asyncio.Future[None]) -> None:
    """Mark a detached delivery's failure as observed (it is already recorded)."""
    if not task.cancelled():
        task.exception()


def delivery_error(exc: BaseException) -> str:
    """Return a short, user-facing reason for a failed delivery."""
    if isinstance(exc, ServiceError):
        text = exc.message
    elif isinstance(exc, ValueError):
        text = str(exc)
    else:
        text = ""
    return (text or "The message could not be sent.")[:500]


class ScheduledMessageService:
    """Validate, store and deliver scheduled conversation messages."""

    #: Reason recorded when a delivery could not finish (process stop).
    INTERRUPTED_ERROR = INTERRUPTED_ERROR

    def __init__(
        self,
        *,
        repository: type[ScheduledMessageRepository] | None = None,
        commands: type[HarnessCommandRepository] | None = None,
        conversations: ConversationService | None = None,
        session_settings: RunSettings | None = None,
        emit: EmitFn | None = None,
    ) -> None:
        self.repository = repository or ScheduledMessageRepository
        self.commands = commands or HarnessCommandRepository
        self.conversations = conversations or ConversationService()
        self.session_settings = session_settings or SessionSettingsService()
        self._emit = emit

    # -- reads ---------------------------------------------------------------

    def snapshot(
        self, session_id: uuid.UUID
    ) -> list[frontend_events.HarnessScheduledMessage]:
        """Return the session's scheduled messages in wire shape."""
        return [
            scheduled_message_payload(row)
            for row in self.repository.list_for_session(session_id)
        ]

    # -- user actions --------------------------------------------------------

    def create(
        self,
        session: HarnessSession,
        draft: ScheduledDraft,
        *,
        user_id: int,
        now: datetime | None = None,
    ) -> HarnessScheduledMessage:
        """Schedule the *draft* message for *session*.

        A client that repeats its request gets the message it scheduled before,
        with the time and run options it asks for now.

        Raises:
            ValueError: Invalid text, time, mode or skills, or a subagent chat.
            AuthenticationError: Another user's external-engine chat.
            ConflictError: ``scheduled_messages_full`` at the per-chat limit,
                ``message_already_sent`` when the client's message went out or was
                withdrawn since, ``execution_interrupted`` when it was sent but the
                chat does not show it.
            ServiceUnavailableError: While the client's message is still being sent.
        """
        self._require_promptable(session, user_id)
        earlier = self._scheduled_before(session.id, draft.client_message_id)
        text = (draft.prompt or "").strip()
        if not text:
            raise ValueError("prompt must not be empty")
        if len(text) > MAX_STEER_CHARS:
            raise ValueError(f"prompt exceeds {MAX_STEER_CHARS} characters")
        normalized_mode = (draft.mode or "").strip().lower()
        if normalized_mode not in {"", "plan", "build"}:
            raise ValueError("mode must be plan or build")
        options: RunOptions = {
            "mode": normalized_mode,
            "model": (draft.model or "").strip(),
            "reasoning_effort": (draft.reasoning_effort or "").strip(),
            "skill_ids": self._validate_skill_ids(draft.skill_ids),
        }
        if earlier is not None and earlier.send_at == _moment(draft.send_at):
            return self._with_options(earlier, options)
        moment = self._validate_send_at(draft.send_at, now=now)
        if earlier is not None:
            return self._changed(session.id, earlier.id, send_at=moment, **options)
        if self.repository.count_for_session(session.id) >= MAX_SCHEDULED_PER_SESSION:
            raise ConflictError(
                f"A chat can hold at most {MAX_SCHEDULED_PER_SESSION} scheduled "
                "messages",
                code="scheduled_messages_full",
            )
        row = self.repository.create(
            session_id=session.id,
            created_by_id=user_id,
            prompt=text,
            send_at=moment,
            client_message_id=draft.client_message_id,
            **options,
        )
        log.info(
            "harness_message_scheduled",
            session_id=str(session.id),
            scheduled_message_id=str(row.id),
        )
        return row

    def _scheduled_before(
        self, session_id: uuid.UUID, client_message_id: uuid.UUID | None
    ) -> HarnessScheduledMessage | None:
        """Return the message an earlier request of the same client stored.

        Only a message that arrived counts as sent: the client forgets its text
        then. It keeps the message's id only while its outcome is open.
        """
        if client_message_id is None:
            return None
        row = self.repository.get_for_client(session_id, client_message_id)
        if row is not None:
            return row
        match self.commands.message_state(session_id, client_message_id):
            case MessageState.FREE:
                return None
            case MessageState.ON_ITS_WAY:
                raise ServiceUnavailableError(
                    "Your message is still being sent. Check the chat before "
                    "sending it again.",
                    code="message_sending",
                )
            case MessageState.ARRIVED:
                raise ConflictError(
                    "This message was already sent or withdrawn",
                    code=MESSAGE_ALREADY_SENT_CODE,
                )
            case MessageState.CUT_OFF:
                raise ConflictError(INTERRUPTED_ERROR, code=INTERRUPTED_CODE)

    def _with_options(
        self, row: HarnessScheduledMessage, options: RunOptions
    ) -> HarnessScheduledMessage:
        """Give a message that still waits for its time other run options."""
        if row.status != HarnessScheduledMessage.Status.PENDING.value or all(
            getattr(row, name) == value for name, value in options.items()
        ):
            return row
        changed = self.repository.update_open(
            row.session_id, row.id, send_at=row.send_at, **options
        )
        return changed or row  # Its time came meanwhile: it is sent as it was.

    def reschedule(
        self,
        session: HarnessSession,
        message_id: uuid.UUID,
        *,
        send_at: datetime,
        now: datetime | None = None,
    ) -> HarnessScheduledMessage:
        """Move a pending or failed message to *send_at*."""
        return self._changed(
            session.id, message_id, send_at=self._validate_send_at(send_at, now=now)
        )

    def _changed(
        self,
        session_id: uuid.UUID,
        message_id: uuid.UUID,
        **changes: Unpack[ScheduledMessageChanges],
    ) -> HarnessScheduledMessage:
        row = self.repository.update_open(session_id, message_id, **changes)
        if row is None:
            self._raise_unavailable(session_id, message_id)
        return row

    def withdraw(
        self, session: HarnessSession, message_id: uuid.UUID
    ) -> HarnessScheduledMessage:
        """Remove a pending or failed message and return it (e.g. to edit it).

        A late repeat of the request that scheduled it does not do so again.
        """
        with transaction.atomic():
            row = self.repository.withdraw(session.id, message_id)
            if row is not None and row.client_message_id is not None:
                self.commands.use_up(session.id, row.client_message_id)
        if row is None:
            self._raise_unavailable(session.id, message_id)
        return row

    async def send_now(
        self,
        session: HarnessSession,
        message_id: uuid.UUID,
        *,
        harness: HarnessDelivery,
    ) -> None:
        """Deliver a pending or failed message immediately.

        The delivery is shielded from request cancellation: once fenced, it
        always ends delivered (row removed) or failed (row kept with reason).
        """
        row = await sync_to_async(self.repository.claim)(
            session.id, message_id, timezone.now()
        )
        if row is None:
            await sync_to_async(self._raise_unavailable)(session.id, message_id)
        await self.publish(session.id)
        settle = asyncio.ensure_future(self._settle(row, harness))
        # A cancelled request leaves the outcome to the shielded task alone.
        settle.add_done_callback(_consume_outcome)
        await asyncio.shield(settle)

    # -- delivery ------------------------------------------------------------

    def claim_due(
        self, now: datetime | None = None, *, limit: int = 20
    ) -> list[HarnessScheduledMessage]:
        """Fence messages whose send time has come."""
        return self.repository.claim_due(now or timezone.now(), limit)

    async def deliver(
        self, message: HarnessScheduledMessage, *, harness: HarnessDelivery
    ) -> None:
        """Send *message* as if its author typed it now.

        A running turn is steered; an idle conversation starts a turn with the
        message's run options. When a run starts or ends in between, the other
        path is taken once. A message whose delivery was interrupted after it had
        arrived is not sent twice; one whose delivery failed is sent anew, as its
        author saw the reason and asked for it.
        """
        chosen = message.client_message_id or message.id
        await sync_to_async(self.commands.release_failed)(message.session_id, chosen)
        harness = harness.for_message(chosen)
        session = await sync_to_async(self.conversations.get_session)(
            message.session_id
        )
        self._require_promptable(session, message.created_by_id)
        for attempt in range(2):
            if await sync_to_async(harness.is_running)(
                session.id
            ) and await self._steer(message, session, harness):
                return
            session = await sync_to_async(self._apply_run_options)(message, harness)
            try:
                await harness.start_run(
                    session,
                    message.prompt,
                    StartRunOptions(
                        organization_id=session.organization_id,
                        workspace_id=str(session.workspace_id),
                        user_id=message.created_by_id,
                        skill_ids=list(message.skill_ids or []),
                    ),
                )
            except ConflictError as exc:
                if exc.code == MESSAGE_ALREADY_SENT_CODE:
                    return
                if attempt or not await sync_to_async(harness.is_running)(session.id):
                    raise
            else:
                return

    @staticmethod
    async def _steer(
        message: HarnessScheduledMessage,
        session: HarnessSession,
        harness: HarnessDelivery,
    ) -> bool:
        """Steer the running turn; False when it ended before the message arrived."""
        try:
            await harness.steer_run(
                session,
                message.prompt,
                user_id=message.created_by_id,
                skill_ids=list(message.skill_ids or []),
            )
        except ConflictError as exc:
            if exc.code not in {NO_ACTIVE_RUN_CODE, MESSAGE_ALREADY_SENT_CODE}:
                raise
            return exc.code == MESSAGE_ALREADY_SENT_CODE
        return True

    async def complete(self, message: HarnessScheduledMessage) -> None:
        """Forget a delivered message and publish the session's list."""
        await sync_to_async(self.repository.delete)(message.id)
        log.info(
            "harness_scheduled_message_sent",
            session_id=str(message.session_id),
            scheduled_message_id=str(message.id),
        )
        await self.publish(message.session_id)

    async def fail(self, message: HarnessScheduledMessage, error: str) -> None:
        """Keep an undelivered message with its reason and publish the list."""
        await sync_to_async(self.repository.fail)(message.id, error[:500])
        log.warning(
            "harness_scheduled_message_failed",
            session_id=str(message.session_id),
            scheduled_message_id=str(message.id),
        )
        await self.publish(message.session_id)

    async def give_back(self, message: HarnessScheduledMessage) -> None:
        """Leave a message whose delivery did not begin to the next worker."""
        await sync_to_async(self.repository.give_back)(message.id)
        await self.publish(message.session_id)

    @staticmethod
    def delivery_error(exc: BaseException) -> str:
        """Return the user-facing reason recorded for a failed delivery."""
        return delivery_error(exc)

    async def recover_stale(self, now: datetime | None = None) -> int:
        """Fail deliveries whose owner stopped before settling them."""
        before = (now or timezone.now()) - STALE_DELIVERY_AFTER
        session_ids = await sync_to_async(self.repository.fail_stale)(
            before, INTERRUPTED_ERROR
        )
        for session_id in session_ids:
            await self.publish(session_id)
        return len(session_ids)

    # -- events --------------------------------------------------------------

    async def publish(self, session_id: uuid.UUID) -> None:
        """Send the session's current list to its workspace (never raises)."""
        try:
            session, messages = await sync_to_async(self._publication)(session_id)
        except NotFoundError:
            return  # Deleted together with its messages.
        workspace_id = str(session.workspace_id)
        data: frontend_events.HarnessScheduledMessages = {
            "workspace_id": workspace_id,
            "session_id": str(session.id),
            "messages": messages,
        }
        try:
            if self._emit is not None:
                await self._emit(
                    FRONTEND_EVENT_SCHEDULED_MESSAGES, dict(data), workspace_id
                )
            else:
                await realtime.emit_to_frontend(
                    FRONTEND_EVENT_SCHEDULED_MESSAGES, data, workspace_id
                )
        except Exception:
            # Publishing is best effort: the list is read again on reconnect.
            log.warning(
                "harness_frontend_emit_failed",
                event_name=FRONTEND_EVENT_SCHEDULED_MESSAGES,
                exc_info=True,
                secret_safe=True,
            )

    # -- internals -----------------------------------------------------------

    def _publication(
        self, session_id: uuid.UUID
    ) -> tuple[HarnessSession, list[frontend_events.HarnessScheduledMessage]]:
        return self.conversations.get_session(session_id), self.snapshot(session_id)

    async def _settle(
        self, message: HarnessScheduledMessage, harness: HarnessDelivery
    ) -> None:
        try:
            await self.deliver(message, harness=harness)
        except BaseException as exc:
            await self.fail(message, delivery_error(exc))
            raise
        await self.complete(message)

    def _apply_run_options(
        self, message: HarnessScheduledMessage, harness: HarnessDelivery
    ) -> HarnessSession:
        """Apply the message's run options like a regular follow-up does."""
        session = self.conversations.get_session(message.session_id)
        if harness.is_message_taken(session.id):
            return session
        if message.mode:
            session = self.session_settings.set_mode(session.id, message.mode)
        if message.model:
            session = self.session_settings.set_model(session.id, message.model)
        if message.reasoning_effort:
            session = self.session_settings.set_reasoning_effort(
                session.id, message.reasoning_effort
            )
        return session

    @staticmethod
    def _require_promptable(session: HarnessSession, user_id: int | None) -> None:
        SessionAccessService.require_user_promptable(session.parent_id)
        SessionAccessService.require_external_owner(
            engine_id=getattr(session, "harness_id", "native") or "native",
            owner_id=getattr(session, "created_by_id", None),
            user_id=user_id,
        )

    @staticmethod
    def _validate_send_at(value: datetime, *, now: datetime | None) -> datetime:
        moment = _moment(value)
        current = now or timezone.now()
        if moment <= current:
            raise ValueError("send_at must be in the future")
        if moment > current + MAX_SCHEDULE_AHEAD:
            raise ValueError("send_at must be within a year")
        return moment

    @staticmethod
    def _validate_skill_ids(value: list[str] | None) -> list[str]:
        skills: list[str] = []
        for skill_id in value or []:
            try:
                normalized = str(uuid.UUID(str(skill_id)))
            except ValueError as exc:
                raise ValueError(f"Invalid skill_id: {skill_id}") from exc
            if normalized not in skills:
                skills.append(normalized)
        return skills

    def _raise_unavailable(
        self, session_id: uuid.UUID, message_id: uuid.UUID
    ) -> NoReturn:
        """Explain why an open-state transition did not apply."""
        if self.repository.get_for_session(session_id, message_id) is None:
            raise NotFoundError("ScheduledMessage", str(message_id))
        raise ConflictError(
            "The message is being sent", code="scheduled_message_sending"
        )
