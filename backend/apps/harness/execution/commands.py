"""Durable API-to-execution commands with explicit live-operation boundaries."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING, NoReturn, TypeVar

from asgiref.sync import sync_to_async
from django.core.serializers.json import DjangoJSONEncoder
from pydantic import JsonValue, TypeAdapter, ValidationError

from apps.harness.contracts.commands import (
    AbortComputerUseCommand,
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
from apps.harness.models.commands import EXECUTION_HEARTBEAT_SECONDS, HarnessCommand
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.commands import (
    ExecutionHeartbeatRepository,
    HarnessCommandRepository,
    SteeringSnapshotRepository,
)
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.runs.settings_snapshot import RunSettingsSnapshot
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
    ServiceUnavailableError,
)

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
}


def _raise_error(error: CommandError) -> NoReturn:
    rebuild = _ERRORS.get(error["type"])
    if rebuild is not None:
        raise rebuild(error)
    raise ServiceError(error["message"], code=error["code"] or "execution_failed")


class HarnessCommandClient:
    """Wait for a durable reply; request cancellation never cancels committed work.

    A request that is still pending after ``liveness_interval`` seconds is checked
    against the execution heartbeat. Without a live worker it fails with
    ``ServiceUnavailableError`` instead of waiting indefinitely.
    """

    def __init__(
        self,
        *,
        repository: type[HarnessCommandRepository] = HarnessCommandRepository,
        heartbeats: type[ExecutionHeartbeatRepository] = ExecutionHeartbeatRepository,
        interval: float = 0.05,
        liveness_interval: float = EXECUTION_HEARTBEAT_SECONDS,
    ) -> None:
        self.repository = repository
        self.heartbeats = heartbeats
        self.interval = interval
        self.liveness_interval = liveness_interval

    async def call(
        self,
        kind: str,
        payload: Mapping[str, object],
        *,
        session_id: uuid.UUID | None = None,
    ) -> JsonValue:
        """Enqueue one operation and wait independently of the API process lifetime."""
        encoded = parse_object(json.dumps(payload, cls=DjangoJSONEncoder))
        admission = asyncio.create_task(
            sync_to_async(self.repository.enqueue)(kind, encoded, session_id)
        )
        row = await asyncio.shield(admission)
        loop = asyncio.get_running_loop()
        liveness_due = loop.time() + self.liveness_interval
        while True:
            state = await sync_to_async(self.repository.get)(row.id)
            if state.state == HarnessCommand.State.COMPLETED:
                result = self.repository.decode_result(state)
                ok = result["ok"] is True
                if ok:
                    return result["value"]
                _raise_error(result["error"])
            if loop.time() >= liveness_due:
                await self._require_execution(state)
                liveness_due = loop.time() + self.liveness_interval
            await asyncio.sleep(self.interval)

    async def _require_execution(self, command: HarnessCommand) -> None:
        """Fail when no live worker can complete a pending request.

        A queued request without any worker is withdrawn, so it never runs later.
        Queued requests behind a live worker are backpressure and keep waiting. A
        claimed request whose owner died keeps its row for startup recovery.
        """
        if command.state == HarnessCommand.State.QUEUED:
            if await sync_to_async(self.heartbeats.is_alive)():
                return
            if await sync_to_async(self.repository.withdraw)(command.id):
                raise ServiceUnavailableError(
                    "Agent execution is unavailable. Try again shortly.",
                    code="execution_unavailable",
                )
            return  # Claimed in the meantime; its owner reports the outcome.
        if await sync_to_async(self.heartbeats.is_alive)(command.owner_id):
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
_ABORT_COMPUTERUSE = TypeAdapter(AbortComputerUseCommand)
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
            "abort_computeruse": self._abort_computeruse,
        }

    async def execute(self, kind: str, payload: JsonObject) -> JsonValue:
        """Validate the payload and invoke only allowed execution operations."""
        handler = self._handlers.get(kind)
        if handler is None:
            raise ValueError(f"Unknown harness command: {kind}")
        return await handler(payload)

    async def _session(self, session_id: uuid.UUID) -> HarnessSession:
        return await sync_to_async(self.service.conversations.get_session)(session_id)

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
        message = await self.service.start_run(
            session,
            command["prompt"],
            command.get("options", DEFAULT_START_RUN_OPTIONS),
        )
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
        return str((await self.service.abort_run(command["session_id"])).id)

    async def _delete(self, payload: JsonObject) -> JsonValue:
        command = _validated(_SESSION, "delete", payload)
        await self.service.delete_session(command["session_id"])
        return None

    async def _steer(self, payload: JsonObject) -> JsonValue:
        command = _validated(_STEER, "steer", payload)
        session = await self._session(command["session_id"])
        entry = await self.service.steer_run(
            session, command["prompt"], user_id=command.get("user_id")
        )
        reply: JsonObject = {**entry.to_payload()}
        return reply

    async def _withdraw(self, payload: JsonObject) -> JsonValue:
        command = _validated(_WITHDRAW, "withdraw", payload)
        session = await self._session(command["session_id"])
        entry = await self.service.withdraw_steer(session, command["steer_id"])
        reply: JsonObject = {**entry.to_payload()}
        return reply

    async def _permission(self, payload: JsonObject) -> JsonValue:
        command = _validated(_PERMISSION, "permission", payload)
        session = await self._session(command["session_id"])
        return await self.service.interactions.resolve_permission(
            session=session,
            request_id=command["request_id"],
            response=command["response"],
        )

    async def _question(self, payload: JsonObject) -> JsonValue:
        command = _validated(_QUESTION, "question", payload)
        session = await self._session(command["session_id"])
        return await self.service.interactions.resolve_question(
            session=session,
            question_id=command["question_id"],
            answers=command["answers"],
            reject=command.get("reject", False),
        )

    async def _abort_computeruse(self, payload: JsonObject) -> JsonValue:
        command = _validated(_ABORT_COMPUTERUSE, "abort_computeruse", payload)
        rows = await self.service.abort_busy_computeruse_for_workspace(
            command["workspace_id"]
        )
        return [str(row.id) for row in rows]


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


def _steer_entry(entry: Mapping[str, JsonValue]) -> SteerEntry:
    return SteerEntry(
        id=str(entry["id"]),
        content=str(entry["content"]),
        created_at=datetime.fromisoformat(str(entry["created_at"])),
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
            "options": options,
            "expected_settings": dict(
                RunSettingsSnapshot.capture(session).to_payload()
            ),
        }
        return await _message(
            await self.client.call(
                "start", _START.dump_python(command, mode="json"), session_id=session.id
            )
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
            skill_ids=_chosen(options.skill_ids, list(captured.skill_ids)),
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
        self, session: HarnessSession, prompt: str, *, user_id: int | None = None
    ) -> SteerEntry:
        """Queue a message at the active execution owner's next boundary."""
        command: SteerCommand = {
            "session_id": session.id,
            "prompt": prompt,
            "user_id": user_id,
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

    async def abort_busy_computeruse_for_workspace(
        self, workspace_id: uuid.UUID
    ) -> list[HarnessSession]:
        """Release computer-use tasks without touching their API worker's lifetime.

        Sessions deleted since their abort are left out.
        """
        command: AbortComputerUseCommand = {"workspace_id": workspace_id}
        result = await self.client.call("abort_computeruse", command)
        if not isinstance(result, list):
            raise ServiceError("Execution reply is not a list", code="bad_reply")
        rows = [
            await sync_to_async(self.sessions.get_by_id)(_reply_id(value))
            for value in result
        ]
        return [row for row in rows if row is not None]
