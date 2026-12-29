"""Durable API-to-execution commands with explicit live-operation boundaries."""

from __future__ import annotations

import asyncio
import copy
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from dataclasses import replace
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING, NoReturn, TypeVar

from asgiref.sync import sync_to_async
from django.core.serializers.json import DjangoJSONEncoder
from django.db import InterfaceError, OperationalError
from pydantic import JsonValue, TypeAdapter, ValidationError

from apps.harness.contracts.commands import (
    MESSAGE_ALREADY_SENT_CODE,
    CommandError,
    EditCommand,
    PermissionCommand,
    PermissionReply,
    QuestionCommand,
    QuestionReply,
    SessionCommand,
    StartCommand,
    SteerCommand,
    WithdrawCommand,
)
from apps.harness.contracts.left_messages import left_start
from apps.harness.contracts.message_skills import MessageSkills
from apps.harness.contracts.runs import (
    DEFAULT_EDIT_OPTIONS,
    DEFAULT_PROVIDER_CHECK,
    DEFAULT_START_RUN_OPTIONS,
    EditOptions,
    NewSession,
    ProviderCheck,
    StartRunOptions,
)
from apps.harness.contracts.steering import SteerEntry
from apps.harness.json_types import JsonObject, parse_object
from apps.harness.models.commands import (
    COMMAND_POLL_SECONDS,
    EXECUTION_HEARTBEAT_SECONDS,
    HarnessCommand,
)
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.commands import (
    HarnessCommandRepository,
    SteeringSnapshotRepository,
    completed_signal,
)
from apps.harness.repositories.execution_workers import ExecutionWorkerRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.settings_snapshot import RunSettingsSnapshot
from apps.harness.runs.skill_selection import usable_skill_ids
from common.database_outages import outlast_outage
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
    ServiceUnavailableError,
)
from common.wake_signals import Wake, wake_signals
from common.write_fence import write_fence

if TYPE_CHECKING:
    from apps.harness.interactions.service import (
        InteractionService,
        PendingInteractions,
    )
    from apps.harness.services import HarnessService

_T = TypeVar("_T")


def _not_found(error: CommandError) -> Exception:
    return NotFoundError(error.get("resource", "Resource"), error.get("identifier"))


#: Exceptions an execution failure is rebuilt into, by the failed type's name.
_ERRORS: dict[str, Callable[[CommandError], Exception]] = {
    "NotFoundError": _not_found,
    "AuthenticationError": lambda error: AuthenticationError(error["message"]),
    "ConflictError": lambda error: ConflictError(error["message"], code=error["code"]),
    "ValueError": lambda error: ValueError(error["message"]),
    # The worker found the database away: the API answers as if it had itself.
    "OperationalError": lambda error: OperationalError(error["message"]),
    "InterfaceError": lambda error: InterfaceError(error["message"]),
}


def error_kind(exc: Exception) -> str:
    """Name what the requester sees *exc* as: the closest type it can rebuild."""
    names = [base.__name__ for base in type(exc).__mro__]
    return next((name for name in names if name in _ERRORS), names[0])


def _raise_error(error: CommandError) -> NoReturn:
    rebuild = _ERRORS.get(error["type"])
    if rebuild is not None:
        raise rebuild(error)
    raise ServiceError(error["message"], code=error["code"] or "execution_failed")


def _unavailable() -> ServiceUnavailableError:
    return ServiceUnavailableError(
        "Agent execution is unavailable. Try again shortly.",
        code="execution_unavailable",
    )


class HarnessCommandClient:
    """Wait for a durable reply; request cancellation never cancels committed work.

    The reply's wake signal ends the wait; ``interval`` is how often the waiter
    looks without one.

    A request that is still pending after ``liveness_interval`` seconds is checked
    against the presence of the execution workers. Without a live worker that can
    serve it, it fails with ``ServiceUnavailableError`` instead of waiting
    indefinitely.

    A client's message carries the client's own id (:meth:`for_message`): however
    often it is sent, one request takes it and answers every repeat, also while it
    is still being carried out.
    """

    def __init__(
        self,
        *,
        repository: type[HarnessCommandRepository] = HarnessCommandRepository,
        workers: type[ExecutionWorkerRepository] = ExecutionWorkerRepository,
        interval: float = COMMAND_POLL_SECONDS,
        liveness_interval: float = EXECUTION_HEARTBEAT_SECONDS,
    ) -> None:
        self.repository = repository
        self.workers = workers
        self.interval = interval
        self.liveness_interval = liveness_interval
        self.client_message_id: uuid.UUID | None = None

    def for_message(self, client_message_id: uuid.UUID) -> HarnessCommandClient:
        """Return a client whose requests carry this message."""
        client = copy.copy(self)
        client.client_message_id = client_message_id
        return client

    def is_message_taken(self, session_id: uuid.UUID) -> bool:
        """Whether a request carries or carried this client's message already."""
        return self.client_message_id is not None and self.repository.is_message_taken(
            session_id, self.client_message_id
        )

    def _enqueue(
        self, kind: str, payload: Mapping[str, object], session_id: uuid.UUID | None
    ) -> HarnessCommand:
        encoded = parse_object(json.dumps(payload, cls=DjangoJSONEncoder))
        if self.client_message_id is None or session_id is None:
            return self.repository.enqueue(kind, encoded, session_id)
        return self.repository.enqueue_message(
            kind, encoded, session_id, self.client_message_id
        )

    async def leave(
        self, kind: str, payload: Mapping[str, object], *, session_id: uuid.UUID
    ) -> None:
        """Enqueue one operation nobody waits for; it stays until a worker takes it."""
        await sync_to_async(self._enqueue)(kind, payload, session_id)

    async def call(
        self,
        kind: str,
        payload: Mapping[str, object],
        *,
        session_id: uuid.UUID | None = None,
    ) -> JsonValue:
        """Enqueue one operation and wait independently of the API process lifetime."""
        admission = asyncio.create_task(
            sync_to_async(self._enqueue)(kind, payload, session_id)
        )
        row = await asyncio.shield(admission)
        loop = asyncio.get_running_loop()
        liveness_due = loop.time() + self.liveness_interval
        reply = Wake()
        with wake_signals().listen(completed_signal(row.id), reply):
            while True:
                try:
                    state = await sync_to_async(self.repository.get)(row.id)
                except HarnessCommand.DoesNotExist:
                    # Another request that waits for the same message withdrew it.
                    raise _unavailable() from None
                if state.state == HarnessCommand.State.COMPLETED:
                    result = self.repository.decode_result(state)
                    ok = result["ok"] is True
                    if ok and state.kind != kind:
                        raise ConflictError(
                            "This message was already sent",
                            code=MESSAGE_ALREADY_SENT_CODE,
                        )
                    if ok:
                        return result["value"]
                    _raise_error(result["error"])
                if loop.time() >= liveness_due:
                    await self._require_execution(state)
                    liveness_due = loop.time() + self.liveness_interval
                await reply.wait(self.interval)

    async def _require_execution(self, command: HarnessCommand) -> None:
        """Fail when no live worker can complete a pending request.

        A queued request nobody can serve is withdrawn, so it never runs later.
        Queued requests behind a live worker are backpressure and keep waiting. A
        claimed request whose owner died keeps its row for the recovery.
        """
        if command.state == HarnessCommand.State.QUEUED:
            if await sync_to_async(self.repository.can_be_served)(command):
                return
            if await sync_to_async(self.repository.withdraw)(command.id):
                raise _unavailable()
            return  # Claimed in the meantime; its owner reports the outcome.
        if await sync_to_async(self.workers.is_alive)(command.owner_id):
            return
        current = await sync_to_async(self.repository.get)(command.id)
        if current.state == HarnessCommand.State.COMPLETED:
            return  # Its owner published the reply before withdrawing presence.
        raise ServiceUnavailableError(
            "Agent execution stopped before finishing this request. "
            "Check the chat before retrying.",
            code="execution_lost",
        )


def _validated(adapter: TypeAdapter[_T], kind: str, payload: JsonObject) -> _T:
    """Validate one command payload without echoing its (private) values."""
    try:
        return adapter.validate_python(payload)
    except ValidationError as exc:
        raise ValueError(f"Invalid harness command payload: {kind}") from exc


_SESSION = TypeAdapter(SessionCommand)
_START = TypeAdapter(StartCommand)
_EDIT = TypeAdapter(EditCommand)
_STEER = TypeAdapter(SteerCommand)
_WITHDRAW = TypeAdapter(WithdrawCommand)
_PERMISSION = TypeAdapter(PermissionCommand)
_QUESTION = TypeAdapter(QuestionCommand)
_PERMISSION_REPLY = TypeAdapter(PermissionReply)
_QUESTION_REPLY = TypeAdapter(QuestionReply)


class HarnessCommandDispatcher:
    """Translate serialized requests to a fixed set of execution-service methods."""

    def __init__(self, service: HarnessService) -> None:
        self.service = service
        self._handlers: dict[str, Callable[[JsonObject], Awaitable[JsonValue]]] = {
            "start": self._start,
            "edit": self._edit,
            "abort": self._abort,
            "delete": self._delete,
            "steer": self._steer,
            "withdraw": self._withdraw,
            "permission": self._permission,
            "question": self._question,
        }

    async def execute(self, kind: str, payload: JsonObject) -> JsonValue:
        """Validate the payload and invoke only allowed execution operations."""
        handler = self._handlers.get(kind)
        if handler is None:
            raise ValueError(f"Unknown harness command: {kind}")
        return await handler(payload)

    async def _session(self, session_id: uuid.UUID) -> HarnessSession:
        return await sync_to_async(self.service.conversations.get_session)(session_id)

    def _as_owner(self, session_id: uuid.UUID) -> AbstractContextManager[object]:
        """Write for the run that drives the session, only while it is owned here."""
        return write_fence(self.service.local_runs.fence_of(session_id))

    def _attending(self, session_id: uuid.UUID) -> AbstractAsyncContextManager[object]:
        """Work on the run of the session, which stays in this worker meanwhile."""
        return self.service.handovers.attending(session_id)

    async def _usable_skills(
        self, session: HarnessSession, skill_ids: list[str], user_id: int | None
    ) -> list[str]:
        """Return the skills of a left message; those deleted since drop out."""
        return await sync_to_async(usable_skill_ids)(
            self.service.skills,
            skill_ids,
            user_id=user_id,
            organization_id=session.organization_id,
        )

    @staticmethod
    def _require_settings(
        session: HarnessSession, expected_settings: JsonObject | None
    ) -> None:
        if expected_settings is not None:
            RunSettingsSnapshot.from_payload(expected_settings).require_current(session)

    async def _start(self, payload: JsonObject) -> JsonValue:
        command = _validated(_START, "start", payload)
        session = await self._session(command["session_id"])
        self._require_settings(session, command.get("expected_settings"))
        options = command.get("options", DEFAULT_START_RUN_OPTIONS)
        if command.get("left"):
            skill_ids = await self._usable_skills(
                session, options.skill_ids, options.user_id
            )
            options = replace(options, skill_ids=skill_ids)
        message = await self.service.start_run(session, command["prompt"], options)
        return str(message.id)

    async def _edit(self, payload: JsonObject) -> JsonValue:
        command = _validated(_EDIT, "edit", payload)
        session = await self._session(command["session_id"])
        self._require_settings(session, command.get("expected_settings"))
        message = await self.service.edit_user_message(
            session.id,
            message_id=command["message_id"],
            prompt=command["prompt"],
            options=command.get("options", DEFAULT_EDIT_OPTIONS),
        )
        return str(message.id)

    async def _abort(self, payload: JsonObject) -> JsonValue:
        command = _validated(_SESSION, "abort", payload)
        async with self._attending(command["session_id"]):
            return str((await self.service.abort_run(command["session_id"])).id)

    async def _delete(self, payload: JsonObject) -> JsonValue:
        command = _validated(_SESSION, "delete", payload)
        async with self._attending(command["session_id"]):
            await self.service.delete_session(command["session_id"])
        return None

    async def _steer(self, payload: JsonObject) -> JsonValue:
        command = _validated(_STEER, "steer", payload)
        session = await self._session(command["session_id"])
        user_id, skill_ids = command.get("user_id"), command.get("skill_ids", [])
        if command.get("left"):
            skill_ids = await self._usable_skills(session, skill_ids, user_id)
        async with self._attending(session.id):
            with self._as_owner(session.id):
                entry = await self.service.steer_run(
                    session,
                    command["prompt"],
                    user_id=user_id,
                    skill_ids=skill_ids,
                    client_message_ids=command.get("client_message_ids", []),
                )
        reply: JsonObject = {**entry.to_payload()}
        return reply

    async def _withdraw(self, payload: JsonObject) -> JsonValue:
        command = _validated(_WITHDRAW, "withdraw", payload)
        session = await self._session(command["session_id"])
        async with self._attending(session.id):
            with self._as_owner(session.id):
                entry = await self.service.withdraw_steer(session, command["steer_id"])
        reply: JsonObject = {**entry.to_payload()}
        return reply

    async def _permission(self, payload: JsonObject) -> JsonValue:
        command = _validated(_PERMISSION, "permission", payload)
        session = await self._session(command["session_id"])
        with self._as_owner(session.id):
            return await self.service.interactions.resolve_permission(
                session=session,
                request_id=command["request_id"],
                response=command["response"],
            )

    async def _question(self, payload: JsonObject) -> JsonValue:
        command = _validated(_QUESTION, "question", payload)
        session = await self._session(command["session_id"])
        with self._as_owner(session.id):
            return await self.service.interactions.resolve_question(
                session=session,
                question_id=command["question_id"],
                answers=command["answers"],
                reject=command.get("reject", False),
            )


def _reply_id(value: JsonValue) -> uuid.UUID:
    """Read the row id an execution command replied with."""
    if not isinstance(value, str):
        raise ServiceError("Execution reply is not an identifier", code="bad_reply")
    return uuid.UUID(value)


async def _message(value: JsonValue) -> HarnessMessage:
    """Load the assistant message an admission command replied with."""
    message_id = _reply_id(value)
    message = await sync_to_async(HarnessMessageRepository.get_by_id)(message_id)
    if message is None:
        raise NotFoundError("HarnessMessage", str(message_id))
    return message


async def _session_row(value: JsonValue) -> HarnessSession:
    """Load the session a control command replied with."""
    session_id = _reply_id(value)
    session = await sync_to_async(HarnessSessionRepository.get_by_id)(session_id)
    if session is None:
        raise NotFoundError("HarnessSession", str(session_id))
    return session


def _strings(value: JsonValue) -> tuple[str, ...]:
    """Read a list of ids; empty when there is none."""
    return tuple(str(item) for item in value) if isinstance(value, list) else ()


def _steer_entry(entry: Mapping[str, JsonValue]) -> SteerEntry:
    """Rebuild a queued steer; its skill bodies stay with the execution owner."""
    return SteerEntry(
        id=str(entry["id"]),
        content=str(entry["content"]),
        created_at=datetime.fromisoformat(str(entry["created_at"])),
        skills=MessageSkills(_strings(entry.get("skill_ids"))),
        client_message_ids=_strings(entry.get("client_message_ids")),
    )


def _steer_reply(value: JsonValue) -> SteerEntry:
    if not isinstance(value, dict):
        raise ServiceError("Execution reply is not a steer", code="bad_reply")
    return _steer_entry(value)


class RemoteInteractions:
    """Read saved gates locally and resolve them in their waiter's execution process."""

    def __init__(self, reads: InteractionService, client: HarnessCommandClient) -> None:
        self._reads = reads
        self._client = client

    def list_pending_interactions(
        self, session_id: uuid.UUID, *, include_descendants: bool = False
    ) -> PendingInteractions:
        """Use saved interaction rows for API and reconnect snapshots."""
        return self._reads.list_pending_interactions(
            session_id, include_descendants=include_descendants
        )

    async def resolve_permission(
        self, *, session: HarnessSession, request_id: uuid.UUID, response: str
    ) -> PermissionReply:
        """Resume the actual permission waiter through its execution owner."""
        command: PermissionCommand = {
            "session_id": session.id,
            "request_id": request_id,
            "response": response,
        }
        reply = await self._client.call("permission", command, session_id=session.id)
        return _PERMISSION_REPLY.validate_python(reply)

    async def resolve_question(
        self,
        *,
        session: HarnessSession,
        question_id: uuid.UUID,
        answers: Sequence[JsonValue],
        reject: bool = False,
    ) -> QuestionReply:
        """Resume the actual question waiter through its execution owner."""
        command: QuestionCommand = {
            "session_id": session.id,
            "question_id": question_id,
            "answers": list(answers),
            "reject": reject,
        }
        reply = await self._client.call("question", command, session_id=session.id)
        return _QUESTION_REPLY.validate_python(reply)


def _chosen(value: _T | None, captured: _T) -> _T:
    """Use an explicit edit option, else the submission-time configuration."""
    return captured if value is None else value


class RemoteHarnessService:
    """API facade: saved conversation services locally, live operations via commands."""

    def __init__(
        self, reads: HarnessService, *, client: HarnessCommandClient | None = None
    ) -> None:
        self._reads = reads
        self.client = client or HarnessCommandClient()
        self.sessions = reads.sessions
        self.messages = reads.messages
        self.parts = reads.parts
        self.conversations = reads.conversations
        self.conversation_events = reads.conversation_events
        self.session_settings = reads.session_settings
        self.workspace_admission = reads.workspace_admission
        self.metadata = reads.metadata
        self.interactions = RemoteInteractions(reads.interactions, self.client)

    def for_message(self, client_message_id: uuid.UUID) -> RemoteHarnessService:
        """Return the facade that sends this message of a client, once at most."""
        return RemoteHarnessService(
            self._reads, client=self.client.for_message(client_message_id)
        )

    def is_message_taken(self, session_id: uuid.UUID) -> bool:
        """Whether the message of :meth:`for_message` was sent before."""
        return self.client.is_message_taken(session_id)

    def _client_message_ids(self) -> list[str]:
        """Return the id the message of :meth:`for_message` keeps in the chat."""
        chosen = self.client.client_message_id
        return [] if chosen is None else [str(chosen)]

    def create_session(self, request: NewSession) -> HarnessSession:
        """Create saved conversation metadata without starting an execution task."""
        return self._reads.create_session(request)

    def validate_provider_for_run(
        self,
        organization_id: uuid.UUID,
        session: HarnessSession,
        check: ProviderCheck = DEFAULT_PROVIDER_CHECK,
    ) -> str:
        """Validate saved provider configuration without executing a run."""
        return self._reads.validate_provider_for_run(organization_id, session, check)

    def is_running(self, session_id: uuid.UUID) -> bool:
        """Read persisted activity across independent API and execution processes."""
        row = self.sessions.get_by_id(session_id)
        return row is not None and row.status == "busy"

    def list_pending_steers(self, session_id: uuid.UUID) -> list[SteerEntry]:
        """Read the execution owner's committed reconnect projection."""
        return [
            _steer_entry(entry) for entry in SteeringSnapshotRepository.get(session_id)
        ]

    async def start_run(
        self,
        session: HarnessSession,
        prompt: str,
        options: StartRunOptions = DEFAULT_START_RUN_OPTIONS,
    ) -> HarnessMessage:
        """Persist an execution request before waiting for its assistant message."""
        command: StartCommand = {
            "session_id": session.id,
            "prompt": prompt,
            "options": replace(options, client_message_ids=self._client_message_ids()),
            "expected_settings": dict(
                RunSettingsSnapshot.capture(session).to_payload()
            ),
        }
        return await _message(
            await self.client.call(
                "start", _START.dump_python(command, mode="json"), session_id=session.id
            )
        )

    async def leave_message(
        self, session: HarnessSession, prompt: str, options: StartRunOptions
    ) -> None:
        """Queue a message for whichever worker is active next.

        Unlike :meth:`start_run` it needs no worker now, this process may end, and
        the settings the chat has by then apply: nobody could send it again.
        """
        payload = left_start(session.id, prompt, options)
        # The id makes one message of a write that has to be repeated.
        client = self.client.for_message(uuid.uuid4())
        await outlast_outage(
            partial(client.leave, "start", payload, session_id=session.id)
        )

    async def edit_user_message(
        self,
        session_id: uuid.UUID,
        *,
        message_id: uuid.UUID,
        prompt: str,
        options: EditOptions = DEFAULT_EDIT_OPTIONS,
    ) -> HarnessMessage:
        """Perform edits and reruns under the execution owner's session fences."""
        session = await sync_to_async(self.conversations.get_session)(session_id)
        captured = RunSettingsSnapshot.capture(session)
        # Unspecified edit options refer to submission-time configuration, not
        # to defaults changed while the command waits for execution. Optional
        # API fields use None for an omitted override.
        merged = replace(
            options,
            mode=_chosen(options.mode, captured.mode),
            model=_chosen(options.model, captured.model),
            reasoning_effort=_chosen(
                options.reasoning_effort, captured.reasoning_effort
            ),
            client_message_ids=self._client_message_ids(),
        )
        command: EditCommand = {
            "session_id": session_id,
            "message_id": message_id,
            "prompt": prompt,
            "options": merged,
            "expected_settings": dict(captured.to_payload()),
        }
        return await _message(
            await self.client.call(
                "edit", _EDIT.dump_python(command, mode="json"), session_id=session_id
            )
        )

    async def abort_run(self, session_id: uuid.UUID) -> HarnessSession:
        """Stop the running task tree in the independent execution process."""
        command: SessionCommand = {"session_id": session_id}
        return await _session_row(
            await self.client.call("abort", command, session_id=session_id)
        )

    async def delete_session(self, session_id: uuid.UUID) -> None:
        """Join active execution before deleting its saved conversation."""
        command: SessionCommand = {"session_id": session_id}
        await self.client.call("delete", command, session_id=session_id)

    async def steer_run(
        self,
        session: HarnessSession,
        prompt: str,
        *,
        user_id: int | None = None,
        skill_ids: list[str] | None = None,
    ) -> SteerEntry:
        """Queue a message at the active execution owner's next boundary."""
        command: SteerCommand = {
            "session_id": session.id,
            "prompt": prompt,
            "user_id": user_id,
            "skill_ids": skill_ids or [],
            "client_message_ids": self._client_message_ids(),
        }
        return _steer_reply(
            await self.client.call("steer", command, session_id=session.id)
        )

    async def withdraw_steer(
        self, session: HarnessSession, steer_id: str
    ) -> SteerEntry:
        """Withdraw an entry from its authoritative execution queue."""
        command: WithdrawCommand = {"session_id": session.id, "steer_id": steer_id}
        return _steer_reply(
            await self.client.call("withdraw", command, session_id=session.id)
        )
