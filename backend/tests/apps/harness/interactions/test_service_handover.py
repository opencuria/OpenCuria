"""A run that moves to another worker while it asks gets its answer once."""

from __future__ import annotations

import asyncio
import itertools
import threading
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import InterfaceError, OperationalError
from django.utils import timezone

from apps.harness.contracts.handover import PauseGate, PauseLevel, RunPausing
from apps.harness.interactions import service as service_module
from apps.harness.interactions.service import InteractionService
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.permissions.models import PermissionRequest
from apps.harness.permissions.repositories import PermissionRequestRepository
from apps.harness.repositories.engine_runs import HarnessRunRepository
from apps.harness.repositories.interactions import QuestionRequestRepository
from apps.harness.repositories.messages import HarnessMessageRepository
from apps.harness.repositories.sessions import HarnessSessionRepository
from common.exceptions import NotFoundError

pytestmark = pytest.mark.django_db(transaction=True)

#: A loaded machine takes many times as long as usual.
WAIT = 20
QUESTIONS = [{"question": "Go on?"}]


class Worker:
    """The interaction service of one execution worker and what it published."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.asked: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.gate = PauseGate()
        self.service = InteractionService(
            emit=self._emit, is_running=lambda _session_id: True
        )

    async def _emit(self, _event: object, data: dict[str, Any], _scope: str) -> None:
        self.events.append(data)
        await self.asked.put(data)

    def permission(self, chat: Chat, **request: Any) -> Awaitable[str]:
        asked: dict[str, Any] = {"action": "make", "call_id": "p", **request}
        return self.service.request_permission(
            *chat, pause=self.gate, tool="bash", **asked
        )

    def question(self, chat: Chat, **request: Any) -> Awaitable[list[Any]]:
        asked: dict[str, Any] = {"questions": QUESTIONS, "call_id": "q", **request}
        return self.service.ask_question(*chat, pause=self.gate, **asked)

    async def leave(self, *waits: asyncio.Task[Any]) -> None:
        """Hand the run over while *waits* wait for the user."""
        self.gate.request(PauseLevel.WAITING)
        ended = await asyncio.wait_for(
            asyncio.gather(*waits, return_exceptions=True), WAIT
        )
        assert [type(end) for end in ended] == [RunPausing] * len(waits)


Chat = tuple[HarnessSession, HarnessMessage]


@pytest.fixture
def chat(harness_workspace: Any) -> Chat:
    session = HarnessSessionRepository.create(
        workspace_id=harness_workspace.id,
        organization_id=harness_workspace.organization_id,
        title="Handover",
        agent_name="build",
    )
    return session, HarnessMessageRepository.create(
        session_id=session.id, role="assistant"
    )


async def _asks(worker: Worker, *asks: Awaitable[Any]) -> list[asyncio.Task[Any]]:
    """Start *asks* on behalf of the run and wait until the user sees them."""
    waits: list[asyncio.Task[Any]] = []
    for ask in asks:
        worker.gate.begin()
        waits.append(asyncio.ensure_future(ask))
        await asyncio.wait_for(worker.asked.get(), WAIT)
    return waits


async def _answer(worker: Worker, chat: Chat) -> None:
    """Approve the permission and answer the question of the chat."""
    permission = await PermissionRequest.objects.aget()
    question = await QuestionRequest.objects.aget()
    await worker.service.resolve_permission(
        session=chat[0], request_id=permission.id, response="once"
    )
    await worker.service.resolve_question(
        session=chat[0], question_id=question.id, answers=["yes"]
    )


@pytest.mark.parametrize("moment", ["before", "between", "after"])
async def test_the_next_worker_uses_the_answer_whenever_it_was_given(
    chat: Chat, moment: str
) -> None:
    old, new = Worker(), Worker()
    waits = await _asks(old, old.permission(chat), old.question(chat))
    if moment == "before":
        # The answer is stored, the run has not noticed it yet and leaves.
        old.gate.request(PauseLevel.WAITING)
        await _answer(old, chat)
    await old.leave(*waits)
    if moment == "between":
        await _answer(new, chat)
    new.gate.begin()
    new.gate.begin()
    resumed: list[asyncio.Future[Any]] = [
        asyncio.ensure_future(new.permission(chat, repeated=True)),
        asyncio.ensure_future(new.question(chat, repeated=True)),
    ]
    if moment == "after":
        await asyncio.sleep(0.05)
        await _answer(new, chat)
    assert await asyncio.wait_for(asyncio.gather(*resumed), WAIT) == ["once", ["yes"]]
    # The user was asked once, in the old worker, and nothing asks again.
    assert await PermissionRequest.objects.acount() == 1
    assert await QuestionRequest.objects.acount() == 1
    assert not any("tool" in event for event in new.events)
    for model in (PermissionRequest, QuestionRequest):
        assert (await model.objects.aget()).consumed_at is not None


async def test_leaving_keeps_the_requests_open(chat: Chat) -> None:
    worker = Worker()
    waits = await _asks(worker, worker.permission(chat), worker.question(chat))
    asked = len(worker.events)
    await worker.leave(*waits)
    assert (await PermissionRequest.objects.aget()).status == "pending"
    assert (await QuestionRequest.objects.aget()).status == "pending"
    assert len(worker.events) == asked


async def test_a_used_answer_is_not_used_again(chat: Chat) -> None:
    """The same call later asks anew; only an interrupted one goes on."""
    worker = Worker()
    waits = await _asks(worker, worker.permission(chat))
    row = await PermissionRequest.objects.aget()
    await worker.service.resolve_permission(
        session=chat[0], request_id=row.id, response="once"
    )
    assert await asyncio.wait_for(waits[0], WAIT) == "once"
    await worker.asked.get()
    again = await _asks(worker, worker.permission(chat, repeated=True))
    assert await PermissionRequest.objects.filter(status="pending").acount() == 1
    again[0].cancel()


async def test_one_answer_never_lets_two_calls_go_on(chat: Chat) -> None:
    """Not even when two workers believe that the run is theirs."""
    old, new = Worker(), Worker()
    waits = await _asks(old, old.permission(chat))
    new.gate.begin()
    waits.append(asyncio.ensure_future(new.permission(chat, repeated=True)))
    await asyncio.sleep(0.05)
    row = await PermissionRequest.objects.aget()
    await new.service.resolve_permission(
        session=chat[0], request_id=row.id, response="once"
    )
    ended = await asyncio.wait_for(asyncio.gather(*waits, return_exceptions=True), WAIT)
    assert sorted(type(end).__name__ for end in ended) == ["ConflictError", "str"]


@pytest.mark.parametrize("kind", ["permission", "question"])
async def test_an_engine_that_renames_its_calls_finds_them_by_content(
    chat: Chat, kind: str
) -> None:
    old, new = Worker(), Worker()
    ask: Callable[..., Awaitable[Any]] = getattr(old, kind)
    await old.leave(*await _asks(old, ask(chat)))
    new.gate.begin()
    resumed = asyncio.ensure_future(
        getattr(new, kind)(chat, call_id="renamed", repeated=True)
    )
    model = _requests_of(kind)
    await asyncio.sleep(0.05)
    assert await model.objects.acount() == 1
    row = await model.objects.aget()
    if kind == "permission":
        await new.service.resolve_permission(
            session=chat[0], request_id=row.id, response="reject"
        )
        assert await asyncio.wait_for(resumed, WAIT) == "reject"
    else:
        await new.service.resolve_question(
            session=chat[0], question_id=row.id, answers=["ok"]
        )
        assert await asyncio.wait_for(resumed, WAIT) == ["ok"]


def _requests_of(kind: str) -> type[PermissionRequest] | type[QuestionRequest]:
    return PermissionRequest if kind == "permission" else QuestionRequest


async def _allow(worker: Worker, chat: Chat, kind: str, request_id: uuid.UUID) -> None:
    """Answer one request in the affirmative."""
    if kind == "permission":
        await worker.service.resolve_permission(
            session=chat[0], request_id=request_id, response="once"
        )
    else:
        await worker.service.resolve_question(
            session=chat[0], question_id=request_id, answers=["yes"]
        )


@pytest.mark.parametrize("kind", ["permission", "question"])
async def test_calls_that_ask_the_same_keep_a_request_each_under_new_ids(
    chat: Chat, kind: str
) -> None:
    old, new = Worker(), Worker()
    asked = [getattr(old, kind)(chat, call_id=call) for call in ("a", "b")]
    await old.leave(*await _asks(old, *asked))
    for _ in asked:
        new.gate.begin()
    # Both look before either has found its request.
    resumed: list[asyncio.Future[Any]] = [
        asyncio.ensure_future(getattr(new, kind)(chat, call_id=call, repeated=True))
        for call in ("renamed", "renamed too")
    ]
    rows = [row async for row in _requests_of(kind).objects.all()]
    assert len(rows) == 2
    for row in rows:
        await _allow(new, chat, kind, row.id)
    answer = "once" if kind == "permission" else ["yes"]
    assert await asyncio.wait_for(asyncio.gather(*resumed), WAIT) == [answer] * 2
    used = _requests_of(kind).objects.filter(consumed_at__isnull=False)
    assert await used.acount() == 2
    assert not any("agent_name" in event for event in new.events)


async def test_a_call_leaves_alone_what_another_one_is_about_to_use(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second one finds both requests before the first has used its answer."""
    old, new = Worker(), Worker()
    asked = [old.permission(chat, call_id=call) for call in ("a", "b")]
    await old.leave(*await _asks(old, *asked))
    async for row in PermissionRequest.objects.all():
        await _allow(new, chat, "permission", row.id)
    requests = new.service.permissions.requests
    find, look = requests.list_asked, requests.get_by_id
    loop, looking = asyncio.get_running_loop(), asyncio.Event()
    second_asks, first_uses = threading.Event(), threading.Event()

    def find_both(**call: Any) -> list[PermissionRequest]:
        found = find(**call)
        assert call["call_id"] == "first" or first_uses.wait(WAIT)
        return found

    def look_at(request_id: uuid.UUID) -> PermissionRequest | None:
        loop.call_soon_threadsafe(looking.set)
        assert second_asks.wait(WAIT)
        return look(request_id)

    def now() -> datetime:
        first_uses.set()
        return timezone.now()

    monkeypatch.setattr(requests, "list_asked", staticmethod(find_both))
    monkeypatch.setattr(requests, "get_by_id", staticmethod(look_at))
    monkeypatch.setattr(service_module, "timezone", SimpleNamespace(now=now))
    new.gate.begin()
    first = asyncio.ensure_future(new.permission(chat, call_id="first", repeated=True))
    await asyncio.wait_for(looking.wait(), WAIT)
    new.gate.begin()
    second = asyncio.ensure_future(
        new.permission(chat, call_id="second", repeated=True)
    )
    await asyncio.sleep(0)
    second_asks.set()
    assert await asyncio.wait_for(asyncio.gather(first, second), WAIT) == ["once"] * 2


@pytest.mark.parametrize("committed", [False, True], ids=["lost", "committed"])
@pytest.mark.parametrize("kind", ["permission", "question"])
async def test_calls_that_ask_the_same_keep_a_request_each_over_an_outage(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, kind: str, committed: bool
) -> None:
    """The database restarts while the second of two parallel calls asks."""
    worker = Worker()
    service = worker.service
    requests = (
        service.permissions.requests if kind == "permission" else service.questions
    )
    create, tries = requests.create, itertools.count(1)

    def interrupted(**request: Any) -> Any:
        if next(tries) != 2:
            return create(**request)
        if committed:
            create(**request)
        raise OperationalError("the database is restarting")

    monkeypatch.setattr(requests, "create", staticmethod(interrupted))
    asked = [getattr(worker, kind)(chat, call_id=call) for call in ("a", "b")]
    waits = await _asks(worker, *asked)
    rows = [row async for row in _requests_of(kind).objects.order_by("created_at")]
    assert [row.call_id for row in rows] == ["a", "b"]
    assert [event["request_id"] for event in worker.events] == [
        str(row.id) for row in rows
    ]
    for row in rows:
        await _allow(worker, chat, kind, row.id)
    answer = "once" if kind == "permission" else ["yes"]
    assert await asyncio.wait_for(asyncio.gather(*waits), WAIT) == [answer] * 2


async def test_an_answer_from_another_process_is_found_without_a_signal(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "ANSWER_LOOK_SECONDS", 0.05)
    worker = Worker()
    waits = await _asks(worker, worker.question(chat))
    await QuestionRequest.objects.all().aupdate(status="answered", answers=["later"])
    assert await asyncio.wait_for(waits[0], WAIT) == ["later"]


async def test_two_answers_at_once_store_one(chat: Chat) -> None:
    worker = Worker()
    waits = await _asks(worker, worker.permission(chat))
    row = await PermissionRequest.objects.aget()
    answers = await asyncio.gather(
        *(
            worker.service.resolve_permission(
                session=chat[0], request_id=row.id, response=response
            )
            for response in ("always", "reject")
        ),
        return_exceptions=True,
    )
    assert sum(isinstance(answer, dict) for answer in answers) == 1
    stored = await PermissionRequest.objects.aget()
    outcome = await asyncio.wait_for(waits[0], WAIT)
    assert outcome == ("once" if stored.status == "approved" else "reject")


async def test_an_answer_that_comes_second_is_refused(
    chat: Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both saw the requests open; the first answer counts, also for the user."""
    worker, session = Worker(), chat[0]
    permissions, questions = PermissionRequestRepository, QuestionRequestRepository
    waits = await _asks(worker, worker.permission(chat), worker.question(chat))
    seen = await PermissionRequest.objects.aget()
    asked = await QuestionRequest.objects.aget()
    await _answer(worker, chat)
    assert await asyncio.wait_for(asyncio.gather(*waits), WAIT) == ["once", ["yes"]]
    told = len(worker.events)

    monkeypatch.setattr(permissions, "get_pending", staticmethod(lambda _id: seen))
    monkeypatch.setattr(permissions, "get_by_id", staticmethod(lambda _id: seen))
    monkeypatch.setattr(questions, "get_by_id", staticmethod(lambda _id: asked))
    with pytest.raises(NotFoundError):
        await worker.service.resolve_permission(
            session=session, request_id=seen.id, response="reject"
        )
    with pytest.raises(NotFoundError):
        await worker.service.resolve_question(
            session=session, question_id=asked.id, answers=[], reject=True
        )
    assert len(worker.events) == told
    assert (await PermissionRequest.objects.aget()).status == "approved"
    assert (await QuestionRequest.objects.aget()).answers == ["yes"]


@pytest.mark.parametrize("by", ["always", "abort"])
async def test_what_the_user_answered_meanwhile_is_not_answered_for_him(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    worker, session = Worker(), chat[0]
    waits = await _asks(
        worker, worker.permission(chat), worker.permission(chat, call_id="other")
    )
    first, other = [
        row async for row in PermissionRequest.objects.order_by("created_at")
    ]
    still_open = staticmethod(lambda *_args, **_filter: [first, other])
    monkeypatch.setattr(
        PermissionRequestRepository, "list_pending_for_session", still_open
    )
    await worker.service.resolve_permission(
        session=session, request_id=other.id, response="reject"
    )
    if by == "always":
        await worker.service.resolve_permission(
            session=session, request_id=first.id, response="always"
        )
    else:
        await worker.service.reject_pending(session)
    expected = ["once" if by == "always" else "reject", "reject"]
    assert await asyncio.wait_for(asyncio.gather(*waits), WAIT) == expected
    decisions = [e["request_id"] for e in worker.events if "decision" in e]
    assert sorted(decisions) == sorted([str(first.id), str(other.id)])


async def test_an_answer_for_a_run_of_another_worker_counts_as_awaited(
    chat: Chat,
) -> None:
    old, api = Worker(), Worker()
    await old.leave(*await _asks(old, old.question(chat)))
    row = await QuestionRequest.objects.aget()
    await sync_to_async(HarnessRunRepository.create_attempt)(
        session_id=chat[0].id,
        assistant_message_id=chat[1].id,
        user_id=None,
        harness_id="native",
        worker_id=None,
    )
    outcome = await api.service.resolve_question(
        session=chat[0], question_id=row.id, answers=["yes"]
    )
    assert outcome["resumed"] is True


@pytest.mark.parametrize("committed", [False, True], ids=["lost", "committed"])
async def test_a_wait_outlasts_a_database_that_is_away(
    chat: Chat, monkeypatch: pytest.MonkeyPatch, committed: bool
) -> None:
    """Users take hours; the run is still there when the database is back."""
    monkeypatch.setattr(service_module, "ANSWER_LOOK_SECONDS", 0.01)
    worker = Worker()
    requests = worker.service.permissions.requests
    look, use = requests.get_by_id, requests.consume
    away = asyncio.Event()
    failed_uses: list[datetime] = []

    def look_at(request_id: uuid.UUID) -> PermissionRequest | None:
        if away.is_set():
            raise OperationalError("the database is starting up")
        return look(request_id)

    def use_once(request_id: uuid.UUID, at: datetime) -> bool:
        if not failed_uses:
            failed_uses.append(at)
            if committed:
                assert use(request_id, at)
            raise InterfaceError("connection already closed")
        return use(request_id, at)

    monkeypatch.setattr(requests, "get_by_id", staticmethod(look_at))
    monkeypatch.setattr(requests, "consume", staticmethod(use_once))
    away.set()
    [waiting] = await _asks(worker, worker.permission(chat))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    away.clear()
    row = await PermissionRequest.objects.aget()
    await worker.service.resolve_permission(
        session=chat[0], request_id=row.id, response="once"
    )
    assert await asyncio.wait_for(waiting, WAIT) == "once"
    await row.arefresh_from_db()
    assert row.consumed_at == failed_uses[0]
