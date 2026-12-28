"""User permission and question interactions shared by all harness engines.

Own durable pending requests, who waits for them and frontend gate events. The
answer in the database counts, whichever worker stored it: a run that moves to
another worker while it asks finds its request there again. Run orchestration
supplies event delivery and a run-status query; this service never imports or
manages run execution.
"""

from __future__ import annotations

import asyncio
import math
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Any, Protocol, TypeVar

import structlog
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.harness.agents.definitions import get_agent
from apps.harness.contracts.handover import PauseGate
from apps.harness.json_types import is_array
from apps.harness.models.interactions import QuestionRequest, QuestionRequestStatus
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.evaluator import ASK, DENY
from apps.harness.permissions.models import (
    PermissionRequest,
    PermissionRequestStatus,
)
from apps.harness.permissions.requests import answered_signal
from apps.harness.permissions.scopes import (
    is_permission_scope,
    permission_display_action,
    permission_scope,
)
from apps.harness.permissions.service import PermissionService
from apps.harness.redaction import redact_action, redact_title
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.database_outages import outlast_outage, outlast_outage_sync
from common.exceptions import ConflictError, NotFoundError
from common.generated import realtime_frontend as frontend_events
from common.wake_signals import Wake, wake_signals

log = structlog.get_logger(__name__)

FRONTEND_EVENT_PERMISSION = frontend_events.HARNESS_PERMISSION_REQUIRED
FRONTEND_EVENT_QUESTION = frontend_events.HARNESS_QUESTION_REQUIRED

EmitFn = Callable[
    [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
]

#: How often a waiting run looks for its answer without a wake signal.
ANSWER_LOOK_SECONDS = 5.0

_Request = TypeVar("_Request", PermissionRequest, QuestionRequest)
_Request_co = TypeVar("_Request_co", PermissionRequest, QuestionRequest, covariant=True)


class AnsweredRequests(Protocol[_Request_co]):
    """Reads the requests of one kind and uses their answers once."""

    def get_by_id(self, request_id: uuid.UUID, /) -> _Request_co | None:
        """Return the request, or None when an edit removed it."""
        ...

    def consume(self, request_id: uuid.UUID, at: datetime, /) -> bool:
        """Use the answer; False when it was used before, not by this call."""
        ...


@dataclass(frozen=True)
class InteractionStores:
    """Persistence and the workspace fence the interaction service settles with."""

    sessions: type[HarnessSessionRepository] = HarnessSessionRepository
    runs: type[HarnessRunRepository] = HarnessRunRepository
    questions: type[QuestionRequestRepository] = QuestionRequestRepository
    permissions: PermissionService = field(default_factory=PermissionService)
    workspace_admission: WorkspaceAdmissionService = field(
        default_factory=WorkspaceAdmissionService
    )


@dataclass(frozen=True)
class PendingInteractions:
    """Pending gates read over one shared session scope."""

    permissions: list[dict[str, Any]]
    questions: list[dict[str, Any]]


def _normalize_question_answers(answers: list[Any]) -> list[Any]:
    """Decode NUL-joined multi-select answers into ``", "``-joined labels.

    NUL cannot be stored in PostgreSQL JSON/text columns and is meaningless
    to the model, so answers are decoded before they are persisted or resumed.
    """
    return [
        ", ".join(part for part in answer.split("\x00") if part)
        if isinstance(answer, str)
        else answer
        for answer in answers
    ]


class InteractionService:
    """Persist, present and settle user interactions without owning agent runs."""

    def __init__(
        self,
        *,
        emit: EmitFn,
        is_running: Callable[[uuid.UUID], bool],
        stores: InteractionStores | None = None,
    ) -> None:
        """Compose persistence, the workspace fence and the caller's ports."""
        stores = stores or InteractionStores()
        self.sessions = stores.sessions
        self._runs = stores.runs
        self.workspace_admission = stores.workspace_admission
        self.questions = stores.questions
        self.permissions = stores.permissions
        self._emit = emit
        self._is_running = is_running
        #: Requests a run of this process waits for, each taken by one call until
        #: that call has used the answer.
        self._awaited: set[uuid.UUID] = set()

    def _session_ids(
        self, session_id: uuid.UUID, *, include_descendants: bool
    ) -> list[uuid.UUID]:
        """Validate the session and select the requested interaction scope."""
        if self.sessions.get_by_id(session_id) is None:
            raise NotFoundError("HarnessSession", str(session_id))
        return (
            self.sessions.list_descendant_ids(session_id)
            if include_descendants
            else [session_id]
        )

    def cancel_waiters(
        self, permission_ids: list[uuid.UUID], question_ids: list[uuid.UUID]
    ) -> None:
        """End the waits for requests that a committed message edit removed."""
        for request_id in (*permission_ids, *question_ids):
            wake_signals().notify(answered_signal(request_id))

    async def _asked_before(
        self, look: Callable[[], list[_Request]]
    ) -> _Request | None:
        """Return the request a repeated call goes on with, if it asked before.

        Identical calls get one each: the caller has to go on to :meth:`_answer`,
        which takes the request, without awaiting anything else.
        """
        rows = await outlast_outage_sync(look)
        return next((row for row in rows if row.id not in self._awaited), None)

    async def _answered(
        self, requests: AnsweredRequests[_Request], request_id: uuid.UUID
    ) -> _Request:
        """Return the request once somebody answered it, wherever that was.

        The user may take days: a database that is away meanwhile is waited for
        as well. The worker decides whether it still owns the run then.

        Raises:
            asyncio.CancelledError: When a message edit removed the request.
        """
        wake, look = Wake(), partial(sync_to_async(requests.get_by_id), request_id)
        with wake_signals().listen(answered_signal(request_id), wake):
            while True:
                row = await outlast_outage(
                    look, seconds=math.inf, interval=ANSWER_LOOK_SECONDS
                )
                if row is None:
                    raise asyncio.CancelledError
                if row.status != "pending":
                    return row
                await wake.wait(ANSWER_LOOK_SECONDS)

    async def _answer(
        self,
        requests: AnsweredRequests[_Request],
        request_id: uuid.UUID,
        pause: PauseGate | None,
    ) -> _Request:
        """Wait for the answer and use it, unless the run leaves meanwhile."""
        self._awaited.add(request_id)
        try:
            row = await (pause or PauseGate()).rest(
                self._answered(requests, request_id), for_user=True
            )
            # The run works again and stays here, so the answer belongs to it alone.
            use = partial(sync_to_async(requests.consume), request_id, timezone.now())
            if not await outlast_outage(use):
                raise ConflictError("The answer was already used")
        finally:
            self._awaited.discard(request_id)
        return row

    def list_pending_interactions(
        self, session_id: uuid.UUID, *, include_descendants: bool = False
    ) -> PendingInteractions:
        """Read both gate types with one tree walk and one name projection.

        Scope and attribution are local to this read; subsequent requests
        always observe newly spawned sessions, gates and agent names.
        """
        session_ids = self._session_ids(
            session_id, include_descendants=include_descendants
        )
        permissions = self.permissions.requests.list_pending_for_sessions(session_ids)
        questions = self.questions.list_pending_for_sessions(session_ids)
        names = self.sessions.agent_names_by_ids(
            list({row.session_id for row in [*permissions, *questions]})
        )
        return PendingInteractions(
            permissions=[self._permission_payload(row, names) for row in permissions],
            questions=[self._question_payload(row, names) for row in questions],
        )

    @staticmethod
    def _pending_gate(
        row: PermissionRequest | QuestionRequest, names: dict[uuid.UUID, str]
    ) -> dict[str, Any]:
        """Return the fields every pending gate payload carries."""
        return {
            "request_id": str(row.id),
            "session_id": str(row.session_id),
            "workspace_id": str(row.workspace_id) if row.workspace_id else "",
            "call_id": row.call_id or "",
            "status": "pending",
            "agent_name": names.get(row.session_id, ""),
        }

    @classmethod
    def _permission_payload(
        cls, row: PermissionRequest, names: dict[uuid.UUID, str]
    ) -> dict[str, Any]:
        return {
            **cls._pending_gate(row, names),
            "tool": row.tool,
            "pattern": permission_display_action(row.pattern),
            "title": row.title or "",
        }

    @classmethod
    def _question_payload(
        cls, row: QuestionRequest, names: dict[uuid.UUID, str]
    ) -> dict[str, Any]:
        return {
            **cls._pending_gate(row, names),
            "questions": list(row.questions or []),
        }

    async def resolve_permission(
        self, *, session: HarnessSession, request_id: uuid.UUID, response: str
    ) -> dict[str, Any]:
        """Resolve a permission request and wake the waiting run."""
        record = await sync_to_async(self.permissions.requests.get_by_id)(request_id)
        if record is None or record.status != "pending":
            raise NotFoundError("PermissionRequest", str(request_id))
        if str(record.session_id) != str(session.id):
            raise NotFoundError("PermissionRequest", str(request_id))
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        try:
            result = await sync_to_async(self.permissions.resolve)(request_id, response)
        except LookupError:
            raise NotFoundError("PermissionRequest", str(request_id)) from None
        await self._emit(
            FRONTEND_EVENT_PERMISSION,
            {
                **(await self._gate_ids(session)),
                "request_id": str(request_id),
                "decision": result.decision,
                "remember": result.remember,
            },
            str(session.workspace_id),
        )
        if str(response).strip().lower() == "always":
            await self._resolve_sibling_permissions(
                session=session,
                tool=record.tool,
                skip_id=request_id,
                decision=result.decision,
                remember=result.remember,
            )
        return {"decision": result.decision, "remember": result.remember}

    async def resolve_question(
        self,
        *,
        session: HarnessSession,
        question_id: uuid.UUID,
        answers: list[Any],
        reject: bool = False,
    ) -> dict[str, Any]:
        """Resolve a question request and resume the waiting tool."""
        record = await sync_to_async(self.questions.get_by_id)(question_id)
        if record is None or record.status != "pending":
            raise NotFoundError("QuestionRequest", str(question_id))
        if str(record.session_id) != str(session.id):
            raise NotFoundError("QuestionRequest", str(question_id))
        await sync_to_async(self.workspace_admission.ensure_interactions_available)(
            session.workspace_id
        )
        status = "rejected" if reject else "answered"
        answers = _normalize_question_answers(list(answers or []))
        if not await sync_to_async(self.questions.resolve)(
            record, answers=answers, status=status
        ):
            raise NotFoundError("QuestionRequest", str(question_id))
        resumed = question_id in self._awaited or await self._has_live_run(session)
        if resumed:
            log.info(
                "harness_question_resumed",
                session_id=str(session.id),
                request_id=str(question_id),
                status=status,
            )
        else:
            # Nobody will use the answer: the run is gone (abort/cancel race).
            # The DB row is resolved, but nothing will wake up — log loudly
            # instead of silently returning 200 while the session stays busy.
            log.warning(
                "harness_question_no_waiter",
                session_id=str(session.id),
                request_id=str(question_id),
                status=status,
                running=self._is_running(session.id),
            )
        await self._emit(
            FRONTEND_EVENT_QUESTION,
            {
                **(await self._gate_ids(session)),
                "request_id": str(question_id),
                "status": status,
            },
            str(session.workspace_id),
        )
        return {
            "request_id": str(question_id),
            "status": status,
            "resumed": resumed,
        }

    async def authorize_file_read(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        path: str,
    ) -> bool:
        """Authorize a Claude user-media read through existing permission gates."""
        action = str(path)
        agent = get_agent(session.agent_name or session.mode or "build")
        decision = self.permissions.evaluator.for_agent(agent.permissions).evaluate(
            "read", action, mode=session.mode or ""
        )
        # Explicit policy denials remain authoritative, including agent hard bans.
        if decision == DENY:
            return False
        if await outlast_outage_sync(
            self.permissions.is_allowlisted,
            session.organization_id,
            "read",
            action,
            session.workspace_id,
        ):
            return True
        if decision == ASK:
            approved = await self.request_permission(
                session,
                assistant,
                tool="read",
                action=action,
                title=f"Read {action}"[:240],
                key="permission_read",
            )
            return approved in {"once", "always", "allow", "approved", "yes"}
        return True

    async def _has_live_run(self, session: HarnessSession) -> bool:
        """Whether a run of the session, in whichever worker, will read an answer."""
        run = await sync_to_async(self._runs.get_open_for_session)(session.id)
        return run is not None

    async def request_permission(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        *,
        pause: PauseGate | None = None,
        repeated: bool = False,
        **kwargs: object,
    ) -> str:
        """Persist an effective ask unless its exact action is allowlisted.

        A *repeated* call asked before in the worker its run came from: it goes
        on with that request, whose answer may have arrived meanwhile. While the
        user is asked the run may leave this worker through *pause*.
        """
        tool = str(kwargs.get("tool", ""))
        display_action = redact_action(str(kwargs.get("action", "")))
        provided_action = str(kwargs.get("permission_action", ""))
        if is_permission_scope(provided_action):
            scope = provided_action
        else:
            raw_action = provided_action or str(kwargs.get("action", ""))
            scope = permission_scope(raw_action, display_action)
        title = redact_title(str(kwargs.get("title", "")))
        call_id = str(kwargs.get("call_id", ""))
        request: PermissionRequest | None = None
        if repeated:
            request = await self._asked_before(
                partial(
                    self.permissions.requests.list_asked,
                    session_id=session.id,
                    message_id=assistant.id,
                    call_id=call_id,
                    tool=tool,
                    pattern=scope,
                )
            )
        if request is None:
            if await outlast_outage_sync(
                self.permissions.is_allowlisted,
                session.organization_id,
                tool,
                scope,
                session.workspace_id,
            ):
                return "once"
            create = partial(
                self.permissions.requests.create,
                id=uuid.uuid4(),
                organization_id=session.organization_id,
                session_id=session.id,
                workspace_id=session.workspace_id,
                tool=tool,
                pattern=scope,
                title=title,
                message_id=assistant.id,
                call_id=call_id,
            )
            request = await outlast_outage_sync(create)
            await self._emit(
                FRONTEND_EVENT_PERMISSION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "tool": tool,
                    "pattern": display_action,
                    "title": title,
                    "call_id": call_id,
                    "agent_name": session.agent_name or "",
                },
                str(session.workspace_id),
            )
        answer = await self._answer(self.permissions.requests, request.id, pause)
        approved = answer.status == PermissionRequestStatus.APPROVED.value
        return "once" if approved else "reject"

    async def ask_question(
        self,
        session: HarnessSession,
        assistant: HarnessMessage,
        *,
        pause: PauseGate | None = None,
        repeated: bool = False,
        **kwargs: object,
    ) -> list[Any]:
        """Persist a question request and wait for user answers.

        *pause* and *repeated* work as in :meth:`request_permission`.
        """
        asked = kwargs.get("questions")
        questions = list(asked) if is_array(asked) else []
        call_id = str(kwargs.get("call_id", ""))
        request: QuestionRequest | None = None
        if repeated:
            request = await self._asked_before(
                partial(
                    self.questions.list_asked,
                    session_id=session.id,
                    message_id=assistant.id,
                    call_id=call_id,
                    questions=questions,
                )
            )
        if request is None:
            create = partial(
                self.questions.create,
                id=uuid.uuid4(),
                organization_id=session.organization_id,
                session_id=session.id,
                workspace_id=session.workspace_id,
                message_id=assistant.id,
                call_id=call_id,
                questions=questions,
            )
            request = await outlast_outage_sync(create)
            await self._emit(
                FRONTEND_EVENT_QUESTION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "questions": questions,
                    "call_id": call_id,
                    "status": "pending",
                    "agent_name": session.agent_name or "",
                },
                str(session.workspace_id),
            )
        try:
            answer = await self._answer(self.questions, request.id, pause)
        except asyncio.CancelledError:
            # Abort while waiting: mark the gate so it never stays
            # pending after the run is gone. resolve_question() would
            # 404 on it otherwise, and the question sheet would linger.
            await self._reject_question(session, request)
            raise
        if answer.status != QuestionRequestStatus.ANSWERED.value:
            raise ValueError("Question rejected by user")
        return list(answer.answers)

    async def _reject_question(
        self, session: HarnessSession, request: QuestionRequest
    ) -> None:
        """Withdraw a question nobody waits for any more, unless it was answered."""
        if await sync_to_async(self.questions.resolve)(
            request, answers=[], status="rejected"
        ):
            await self._emit(
                FRONTEND_EVENT_QUESTION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "status": "rejected",
                },
                str(session.workspace_id),
            )

    async def reject_pending(self, session: HarnessSession) -> None:
        """Reject leftover permission and question gates after abort."""
        pending_perms = await sync_to_async(
            self.permissions.requests.list_pending_for_session
        )(session.id)
        pending_questions = await sync_to_async(
            self.questions.list_pending_for_session
        )(session.id)
        for request in pending_perms:
            if not await sync_to_async(self.permissions.requests.mark_resolved)(
                request, approved=False, remember="once"
            ):
                continue
            await self._emit(
                FRONTEND_EVENT_PERMISSION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "decision": "reject",
                    "remember": "once",
                },
                str(session.workspace_id),
            )
        for request in pending_questions:
            await self._reject_question(session, request)

    async def _resolve_sibling_permissions(
        self,
        *,
        session: HarnessSession,
        tool: str,
        skip_id: uuid.UUID,
        decision: str,
        remember: str,
    ) -> None:
        """Approve remaining pending asks for the same tool in this session."""
        pending = await sync_to_async(
            self.permissions.requests.list_pending_for_session
        )(session.id, tool=tool)
        for sibling in pending:
            if sibling.id == skip_id:
                continue
            allowlisted = await sync_to_async(self.permissions.is_allowlisted)(
                session.organization_id,
                sibling.tool,
                sibling.pattern,
                session.workspace_id,
            )
            if not allowlisted:
                continue
            if not await sync_to_async(self.permissions.requests.mark_resolved)(
                sibling, approved=True, remember="always"
            ):
                continue
            await self._emit(
                FRONTEND_EVENT_PERMISSION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(sibling.id),
                    "decision": decision,
                    "remember": remember,
                },
                str(session.workspace_id),
            )

    async def _gate_ids(self, session: HarnessSession) -> dict[str, str]:
        """Workspace, session, and root session ids for gate events."""
        root_id = await outlast_outage_sync(self.sessions.get_root_id, session)
        return {
            "workspace_id": str(session.workspace_id),
            "session_id": str(session.id),
            "root_session_id": str(root_id),
        }

    async def reject_sessions(self, keys: set[str]) -> None:
        """Reject permission and question gates for every session in *keys*."""
        ids: list[uuid.UUID] = []
        for key in keys:
            try:
                ids.append(uuid.UUID(key))
            except ValueError:
                continue
        if not ids:
            return
        rows = await sync_to_async(self.sessions.list_by_ids)(ids)
        for row in rows:
            await self.reject_pending(row)
