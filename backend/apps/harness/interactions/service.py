"""User permission and question interactions shared by all harness engines.

Own durable pending requests, their live waiters and frontend gate events.
Run orchestration supplies event delivery and a run-status query; this service
never imports or manages run execution.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog
from asgiref.sync import sync_to_async

from apps.harness.agents.definitions import get_agent
from apps.harness.json_types import is_array
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.evaluator import ASK, DENY
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.scopes import (
    is_permission_scope,
    permission_display_action,
    permission_scope,
)
from apps.harness.permissions.service import PermissionService
from apps.harness.redaction import redact_action, redact_title
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.runners.services.workspace_admission import WorkspaceAdmissionService
from common.exceptions import NotFoundError
from common.generated import realtime_frontend as frontend_events

log = structlog.get_logger(__name__)

FRONTEND_EVENT_PERMISSION = frontend_events.HARNESS_PERMISSION_REQUIRED
FRONTEND_EVENT_QUESTION = frontend_events.HARNESS_QUESTION_REQUIRED

EmitFn = Callable[
    [frontend_events.ServerEvent[Any], dict[str, Any], str], Awaitable[None]
]


@dataclass(frozen=True)
class InteractionStores:
    """Persistence and the workspace fence the interaction service settles with."""

    sessions: type[HarnessSessionRepository] = HarnessSessionRepository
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
        self.workspace_admission = stores.workspace_admission
        self.questions = stores.questions
        self.permissions = stores.permissions
        self._emit = emit
        self._is_running = is_running
        self._pending_permissions: dict[str, asyncio.Future[str]] = {}
        self._pending_questions: dict[str, asyncio.Future[list[Any]]] = {}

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
        """Cancel live waiters for requests removed by a committed message edit."""
        for pending, request_ids in (
            (self._pending_permissions, permission_ids),
            (self._pending_questions, question_ids),
        ):
            for request_id in request_ids:
                future = pending.pop(str(request_id), None)
                if future is not None and not future.done():
                    future.cancel()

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
        result = await sync_to_async(self.permissions.resolve)(request_id, response)
        future = self._pending_permissions.pop(str(request_id), None)
        if future is not None and not future.done():
            future.set_result(result.decision)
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
        await sync_to_async(self.questions.resolve)(
            record,
            answers=answers,
            status=status,
        )
        future = self._pending_questions.pop(str(question_id), None)
        resumed = False
        if future is not None and not future.done():
            if reject:
                future.set_exception(ValueError("Question rejected by user"))
            else:
                future.set_result(answers)
            resumed = True
        if resumed:
            log.info(
                "harness_question_resumed",
                session_id=str(session.id),
                request_id=str(question_id),
                status=status,
            )
        else:
            # No live waiter: the run task is gone (abort/cancel race or
            # process restart dropped the in-memory future). The DB row is
            # resolved, but nothing will wake up — log loudly instead of
            # silently returning 200 while the session stays busy.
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
        if await sync_to_async(self.permissions.is_allowlisted)(
            session.organization_id, "read", action, session.workspace_id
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

    async def request_permission(
        self, session: HarnessSession, assistant: HarnessMessage, **kwargs: object
    ) -> str:
        """Persist an effective ask unless its exact action is allowlisted."""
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
        allowlisted = await sync_to_async(self.permissions.is_allowlisted)(
            session.organization_id,
            tool,
            scope,
            session.workspace_id,
        )
        if allowlisted:
            return "once"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str] = loop.create_future()
        request = await sync_to_async(self.permissions.requests.create)(
            organization_id=session.organization_id,
            session_id=session.id,
            workspace_id=session.workspace_id,
            tool=tool,
            pattern=scope,
            title=title,
            message_id=assistant.id,
            call_id=call_id,
        )
        self._pending_permissions[str(request.id)] = future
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
        try:
            decision = await future
        finally:
            self._pending_permissions.pop(str(request.id), None)
        return "once" if decision == "allow" else "reject"

    async def ask_question(
        self, session: HarnessSession, assistant: HarnessMessage, **kwargs: object
    ) -> list[Any]:
        """Persist a question request and wait for user answers."""
        asked = kwargs.get("questions")
        questions = list(asked) if is_array(asked) else []
        call_id = str(kwargs.get("call_id", ""))
        loop = asyncio.get_running_loop()
        future: asyncio.Future[list[Any]] = loop.create_future()
        request = await sync_to_async(self.questions.create)(
            organization_id=session.organization_id,
            session_id=session.id,
            workspace_id=session.workspace_id,
            message_id=assistant.id,
            call_id=call_id,
            questions=questions,
        )
        self._pending_questions[str(request.id)] = future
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
            return await future
        except asyncio.CancelledError:
            # Abort while waiting: mark the gate so it never stays
            # pending after the run is gone. resolve_question() would
            # 404 on it otherwise, and the question sheet would linger.
            await sync_to_async(self.questions.resolve)(
                request,
                answers=[],
                status="rejected",
            )
            await self._emit(
                FRONTEND_EVENT_QUESTION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "status": "rejected",
                },
                str(session.workspace_id),
            )
            raise
        finally:
            self._pending_questions.pop(str(request.id), None)

    async def reject_pending(self, session: HarnessSession) -> None:
        """Reject leftover permission and question gates after abort."""
        pending_perms = await sync_to_async(
            self.permissions.requests.list_pending_for_session
        )(session.id)
        pending_questions = await sync_to_async(
            self.questions.list_pending_for_session
        )(session.id)
        workspace_id = str(session.workspace_id)
        for request in pending_perms:
            await sync_to_async(self.permissions.requests.mark_resolved)(
                request, approved=False, remember="once"
            )
            future = self._pending_permissions.pop(str(request.id), None)
            if future is not None and not future.done():
                future.cancel()
            await self._emit(
                FRONTEND_EVENT_PERMISSION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "decision": "reject",
                    "remember": "once",
                },
                workspace_id,
            )
        for request in pending_questions:
            await sync_to_async(self.questions.resolve)(
                request,
                answers=[],
                status="rejected",
            )
            future = self._pending_questions.pop(str(request.id), None)
            if future is not None and not future.done():
                future.cancel()
            await self._emit(
                FRONTEND_EVENT_QUESTION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": str(request.id),
                    "status": "rejected",
                },
                workspace_id,
            )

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
            await sync_to_async(self.permissions.requests.mark_resolved)(
                sibling, approved=True, remember="always"
            )
            sid = str(sibling.id)
            future = self._pending_permissions.pop(sid, None)
            if future is not None and not future.done():
                future.set_result(decision)
            await self._emit(
                FRONTEND_EVENT_PERMISSION,
                {
                    **(await self._gate_ids(session)),
                    "request_id": sid,
                    "decision": decision,
                    "remember": remember,
                },
                str(session.workspace_id),
            )

    async def _gate_ids(self, session: HarnessSession) -> dict[str, str]:
        """Workspace, session, and root session ids for gate events."""
        root_id = await sync_to_async(self.sessions.get_root_id)(session)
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
