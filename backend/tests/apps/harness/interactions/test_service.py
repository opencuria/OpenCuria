"""Characterize user interactions independently of agent execution."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest

from apps.harness.contracts.runs import NewSession
from apps.harness.interactions.service import InteractionService
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.evaluator import PermissionEvaluator
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from apps.harness.services import HarnessService
from common.exceptions import NotFoundError

pytestmark = pytest.mark.django_db(transaction=True)

InteractionSetup = tuple[
    InteractionService,
    HarnessSession,
    HarnessMessage,
    list[tuple[str, dict[str, Any]]],
    asyncio.Queue[dict[str, Any]],
]


@pytest.fixture
def interaction_setup(harness_workspace: Any) -> InteractionSetup:
    """Use real persistence and capture the existing frontend event contract."""
    events: list[tuple[str, dict[str, Any]]] = []
    emitted: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def emit(name: str, data: dict[str, Any], _workspace_id: str) -> None:
        events.append((name, data))
        await emitted.put(data)

    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        title="Interaction",
        agent_name="build",
    )
    assistant = HarnessMessageRepository.create(session_id=session.id, role="assistant")
    return (
        InteractionService(emit=emit, is_running=lambda _session_id: False),
        session,
        assistant,
        events,
        emitted,
    )


@pytest.mark.parametrize("kind", ["permission", "question"])
@pytest.mark.parametrize("state", ["missing", "foreign", "resolved"])
async def test_resolve_requires_pending_request_from_same_session(
    interaction_setup: InteractionSetup, kind: str, state: str
) -> None:
    """Unknown, settled and other-session IDs cannot emit or change a gate."""
    service, session, _, events, _ = interaction_setup
    session_id = uuid.uuid4() if state == "foreign" else session.id
    if kind == "question":
        row = QuestionRequestRepository.create(
            organization_id=session.organization_id,
            session_id=session_id,
            workspace_id=session.workspace_id,
            questions=[{"question": "Go?"}],
        )
        if state == "resolved":
            QuestionRequestRepository.resolve(row, answers=["yes"], status="answered")
        resolve = service.resolve_question(
            session=session,
            question_id=uuid.uuid4() if state == "missing" else row.id,
            answers=["changed"],
        )
    else:
        row = PermissionRequestRepository.create(
            organization_id=session.organization_id,
            session_id=session_id,
            workspace_id=session.workspace_id,
            tool="bash",
            pattern="ls",
        )
        if state == "resolved":
            PermissionRequestRepository.mark_resolved(
                row, approved=True, remember="once"
            )
        resolve = service.resolve_permission(
            session=session,
            request_id=uuid.uuid4() if state == "missing" else row.id,
            response="reject",
        )
    row.refresh_from_db()
    previous_status = row.status
    with pytest.raises(NotFoundError):
        await resolve
    row.refresh_from_db()
    assert row.status == previous_status
    assert events == []


@pytest.mark.parametrize(("response", "allowed"), [("once", True), ("reject", False)])
async def test_a_file_behind_a_rule_is_read_only_after_the_user_agreed(
    interaction_setup: InteractionSetup, response: str, allowed: bool
) -> None:
    """Other files are read without a question, this one as the user answers."""
    service, session, assistant, events, emitted = interaction_setup
    service.permissions.evaluator = PermissionEvaluator(
        global_rules={"read": {"*.env": "ask"}}
    )
    assert await service.authorize_file_read(session, assistant, "/workspace/a.png")
    assert events == []

    reading = asyncio.create_task(
        service.authorize_file_read(session, assistant, "/workspace/.env")
    )
    pending = await asyncio.wait_for(emitted.get(), timeout=2)
    assert (pending["tool"], pending["title"]) == ("read", "Read /workspace/.env")
    await service.resolve_permission(
        session=session,
        request_id=uuid.UUID(pending["request_id"]),
        response=response,
    )

    assert await asyncio.wait_for(reading, timeout=2) is allowed


async def test_question_rejection_wakes_waiter(
    interaction_setup: InteractionSetup,
) -> None:
    """Declining rejects the persisted request and raises in the waiting tool."""
    service, session, assistant, events, emitted = interaction_setup
    task = asyncio.create_task(
        service.ask_question(
            session, assistant, questions=[{"question": "Continue?"}], call_id="call-1"
        )
    )
    pending = await asyncio.wait_for(emitted.get(), timeout=2)
    outcome = await service.resolve_question(
        session=session,
        question_id=uuid.UUID(pending["request_id"]),
        answers=[],
        reject=True,
    )
    with pytest.raises(ValueError, match="Question rejected by user"):
        await asyncio.wait_for(task, timeout=2)
    assert outcome == {
        "request_id": pending["request_id"],
        "status": "rejected",
        "resumed": True,
    }
    row = QuestionRequestRepository.get_by_id(uuid.UUID(pending["request_id"]))
    assert row is not None
    assert row.status == "rejected"
    assert service._awaited == set()
    assert events[-1] == (
        "harness.question_required",
        {
            "workspace_id": str(session.workspace_id),
            "session_id": str(session.id),
            "root_session_id": str(session.id),
            "request_id": pending["request_id"],
            "status": "rejected",
        },
    )


async def test_cancelled_question_rejects_persistence_and_clears_waiter(
    interaction_setup: InteractionSetup,
) -> None:
    """Tool timeout/cancellation cannot leave a pending question behind."""
    service, session, assistant, events, emitted = interaction_setup
    task = asyncio.create_task(
        service.ask_question(session, assistant, questions=[{"question": "Continue?"}])
    )
    pending = await asyncio.wait_for(emitted.get(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = QuestionRequestRepository.get_by_id(uuid.UUID(pending["request_id"]))
    assert row is not None
    assert row.status == "rejected"
    assert row.answers == []
    assert service._awaited == set()
    assert events[-1][1]["status"] == "rejected"


async def test_question_without_waiter_still_persists_answer(
    interaction_setup: InteractionSetup,
) -> None:
    """Restarted processes report resumed=False while settling durable state."""
    service, session, _, events, _ = interaction_setup
    row = QuestionRequestRepository.create(
        organization_id=session.organization_id,
        session_id=session.id,
        questions=[{"question": "Languages?", "multiple": True}],
    )
    outcome = await service.resolve_question(
        session=session, question_id=row.id, answers=["Python\x00Go"]
    )
    row.refresh_from_db()
    assert outcome["resumed"] is False
    assert row.status == "answered"
    assert row.answers == ["Python, Go"]
    assert events[-1][1]["status"] == "answered"


async def _asked(
    service: InteractionService,
    session: HarnessSession,
    assistant: HarnessMessage,
    title: str,
    tasks: list[asyncio.Task[Any]],
    emitted: asyncio.Queue[dict[str, Any]],
) -> dict[str, Any]:
    """Ask *title* in a task tracked in *tasks*; return its emitted request."""
    tasks.append(
        asyncio.create_task(
            service.ask_question(session, assistant, questions=[{"question": title}])
        )
    )
    return await asyncio.wait_for(emitted.get(), timeout=2)


async def test_message_edit_cancels_only_removed_interaction_waiters(
    interaction_setup: InteractionSetup,
) -> None:
    """Suffix cleanup cancels both gate kinds while earlier questions still work."""
    service, session, assistant, _, emitted = interaction_setup
    tasks: list[asyncio.Task[Any]] = []
    try:
        tasks.append(
            asyncio.create_task(
                service.request_permission(
                    session, assistant, tool="bash", action="git status"
                )
            )
        )
        permission = await asyncio.wait_for(emitted.get(), timeout=2)
        removed, kept = [
            await _asked(service, session, assistant, title, tasks, emitted)
            for title in ("Removed?", "Keep?")
        ]

        # Whatever changes the rows wakes the waits: removed ones end.
        PermissionRequest.objects.filter(id=permission["request_id"]).delete()
        QuestionRequest.objects.filter(id=removed["request_id"]).delete()
        service.cancel_waiters(
            [uuid.UUID(permission["request_id"])],
            [uuid.UUID(removed["request_id"]), uuid.UUID(kept["request_id"])],
        )
        for task in tasks[:2]:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=2)
        assert not tasks[2].done()
        outcome = await service.resolve_question(
            session=session,
            question_id=uuid.UUID(kept["request_id"]),
            answers=["still works"],
        )
        assert outcome["resumed"] is True
        assert await asyncio.wait_for(tasks[2], timeout=2) == ["still works"]
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.django_db(transaction=True)
async def test_resolve_question_decodes_multi_select_answers(
    harness_workspace,
) -> None:
    """NUL-joined multi-select answers are stored and resumed as readable text.

    PostgreSQL rejects NUL in JSON, so the raw wire value made answering fail.
    """
    from asgiref.sync import sync_to_async

    service = HarnessService()
    session = await sync_to_async(service.create_session)(
        NewSession(
            workspace_id=harness_workspace.id,
            organization_id=harness_workspace.organization_id,
            prompt="hi",
        ),
    )
    request = await sync_to_async(QuestionRequestRepository.create)(
        organization_id=session.organization_id,
        session_id=session.id,
        workspace_id=harness_workspace.id,
        questions=[
            {"question": "Languages?", "multiple": True},
            {"question": "Name?"},
        ],
    )
    await service.interactions.resolve_question(
        session=session,
        question_id=request.id,
        answers=["Python\x00Go\x00my own", "Ada"],
    )

    stored = await sync_to_async(QuestionRequest.objects.get)(id=request.id)
    assert stored.answers == ["Python, Go, my own", "Ada"]


async def test_ending_sessions_rejects_only_what_nobody_answered(
    interaction_setup: InteractionSetup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user may answer while the run ends; keys of other work are no sessions."""
    service, session, _, events, _ = interaction_setup
    answered, waiting = [
        PermissionRequestRepository.create(
            organization_id=session.organization_id,
            session_id=session.id,
            workspace_id=session.workspace_id,
            tool="bash",
            pattern=pattern,
        )
        for pattern in ("ls", "pwd")
    ]
    question = QuestionRequestRepository.create(
        organization_id=session.organization_id,
        session_id=session.id,
        workspace_id=session.workspace_id,
        questions=[{"question": "Go?"}],
    )
    seen = list(PermissionRequestRepository.list_pending_for_session(session.id))
    monkeypatch.setattr(
        service.permissions.requests, "list_pending_for_session", lambda _id: seen
    )
    PermissionRequestRepository.mark_resolved(answered, approved=True, remember="once")

    await service.reject_sessions({"not-a-session"})
    assert not events
    await service.reject_sessions({"not-a-session", str(session.id)})

    assert [
        (data["request_id"], data.get("decision", data.get("status")))
        for _, data in events
    ] == [(str(waiting.id), "reject"), (str(question.id), "rejected")]
    await answered.arefresh_from_db()
    assert answered.status == "approved"
