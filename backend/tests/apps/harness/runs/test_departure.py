"""Tests for the moment in which a run becomes the next worker's."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.db import InterfaceError, OperationalError

from apps.harness.agent_settings.service import ProviderConfigService
from apps.harness.engines.runs import HarnessRunService
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessSession
from apps.harness.repositories.run_handover import RunHandoverRepository
from apps.harness.runs import departure
from apps.harness.runs.run_tree import TreeBrokenError
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.workers import (
    PATIENCE,
    TITLE_MODEL,
    Office,
    Worker,
    answer_of,
    is_ready,
    pending_question,
    poll_until,
    question,
    run_of,
    subagent,
    subagent_of,
)

__all__ = ["office"]
pytestmark = pytest.mark.django_db(transaction=True)


async def _turn_of(chat: HarnessSession) -> ProviderTurn:
    return await ProviderTurn.objects.aget(assistant_message__session=chat)


def _idle_events(worker: Worker, chat: HarnessSession) -> int:
    return sum(
        event.get("status") == "idle" and event["session_id"] == str(chat.id)
        for event in worker.events
    )


# -- the title of the chat


@pytest.fixture
async def titled(office: Office) -> Office:
    """An installation whose chats get a title from a small model."""
    await sync_to_async(ProviderConfigService().save_config)(
        organization_id=office.workspace.organization_id, small_model=TITLE_MODEL
    )
    return office


async def _title_of(chat: HarnessSession) -> str:
    return (await HarnessSession.objects.aget(id=chat.id)).title


async def test_the_title_the_chat_was_to_get_is_generated_by_the_next_worker(
    titled: Office,
) -> None:
    old = await titled.open()
    chat = await titled.begin(old, "prompt", [question("which?")])
    asked = await pending_question(chat)
    await poll_until(lambda: titled.model.asked[TITLE_MODEL, 0] == 1)

    new = await titled.open()
    await old.send_away()
    await new.handovers.adopt_ready()
    await poll_until(lambda: titled.model.asked[TITLE_MODEL, 0] == 2)
    turn = await _turn_of(chat)
    # One hold for the answer and one for the title, like before the move.
    assert (turn.active, len(turn.holder_tokens)) == (True, 2)
    await new.reply(asked, "this")
    assert (await new.finished(chat)).finish == "stop"
    # The answer is complete; its accounts are still in use by the title.
    assert (await _turn_of(chat)).active
    titled.model.titles.set()

    async def released() -> bool:
        return not (await _turn_of(chat)).active

    await poll_until(released)
    assert await _title_of(chat) == "A title"
    assert (await _turn_of(chat)).holder_tokens == []


async def test_a_run_that_stays_after_all_still_gets_its_title(
    titled: Office, monkeypatch
) -> None:
    old = await titled.open()
    chat = await titled.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    await poll_until(lambda: titled.model.asked[TITLE_MODEL, 0] == 1)

    def refuse(_runs: object) -> None:
        raise ValueError("no")

    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(refuse))
    await old.send_away()
    assert (await answer_of(chat)).finish == "error"
    titled.model.titles.set()

    async def named() -> bool:
        return await _title_of(chat) == "A title"

    await poll_until(named)


# -- the write that gives the run away


@pytest.mark.parametrize("committed", [False, True], ids=["lost", "committed"])
async def test_an_outage_only_delays_the_departure(
    office: Office, monkeypatch, committed
) -> None:
    """Also when the write arrived and only its answer was lost."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    asked = await pending_question(chat)
    store = RunHandoverRepository.store_ready
    outages: list[type[Exception]] = [InterfaceError, OperationalError]
    if committed:
        outages.pop()

    def failing(runs: Any) -> None:
        if committed:
            store(runs)
        if outages:
            raise outages.pop()("the database is away")
        store(runs)

    monkeypatch.setattr(departure.outlast_outage, "__kwdefaults__", _QUICK)
    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(failing))
    new = await office.open()
    await old.send_away()
    assert await is_ready(chat)
    await new.handovers.adopt_ready()
    await new.reply(asked, "this")
    assert (await new.finished(chat)).finish == "stop"
    assert (await run_of(chat)).handover_count == 1


_QUICK = {"seconds": 60.0, "interval": 0.01}


async def test_a_run_that_cannot_be_given_away_ends_here(
    office: Office, monkeypatch
) -> None:
    def refuse(_runs: object) -> None:
        raise ValueError("no")

    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(refuse))
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    await old.send_away()

    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("error", "idle")
    assert answer.error
    assert (await run_of(chat)).status == "error"
    assert not (await _turn_of(chat)).active
    assert _idle_events(old, chat) == 1


async def test_a_run_that_was_taken_over_is_left_alone(office: Office) -> None:
    """Recovery owns it: the worker that lost it writes and says nothing."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    run = await run_of(chat)
    taken = await sync_to_async(HarnessRunService().repository.take_for_recovery)(run)
    assert taken is not None
    await old.send_away()

    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("", "busy")
    assert not old.service.is_running(chat.id)
    assert _idle_events(old, chat) == 0
    assert (await run_of(chat)).owner_token == taken.owner_token


async def test_no_run_of_a_tree_leaves_when_one_cannot(
    office: Office, monkeypatch
) -> None:
    """The subagent has its own error; the one that waited says what happened."""
    office.model.scripts["child"] = [[question("which?")]]
    old = await office.open()
    chat = await office.begin(old, "prompt", [subagent("child")])
    child = await subagent_of(chat)
    await pending_question(child)
    pack = departure.pack_run

    def packing(engine: str, state: Any, run: Any) -> Any:
        if run.depth:
            raise ValueError("no")
        return pack(engine, state, run)

    monkeypatch.setattr(departure, "pack_run", packing)
    await old.send_away()

    answer, below = await answer_of(chat), await answer_of(child)
    assert (answer.finish, answer.session.status) == ("error", "idle")
    assert answer.error == str(TreeBrokenError())
    assert (below.finish, below.session.status) == ("error", "idle")
    assert not await HarnessRun.objects.exclude(handover_status="").aexists()
    # The user can go on right away.
    old.handovers.withdraw()
    await old.service.start_run(await _fresh(chat), "again", office.options(chat))
    assert (await old.finished(chat)).content == "prompt done"


async def _fresh(chat: HarnessSession) -> HarnessSession:
    return await HarnessSession.objects.aget(id=chat.id)


async def test_a_stop_overtakes_a_run_on_its_way_out(
    office: Office, monkeypatch
) -> None:
    """Until the write is certain a stop ends the run here, as it would before."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)

    def stopped(_runs: object) -> None:
        old.service.run_registry.request_abort(str(chat.id))
        raise ValueError("no")

    monkeypatch.setattr(RunHandoverRepository, "store_ready", staticmethod(stopped))
    await old.send_away()
    assert not old.service.is_running(chat.id)
    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("aborted", "idle")


async def test_a_departed_run_leaves_nothing_behind(office: Office) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    await old.send_away()
    registry = old.service.run_registry
    assert registry.get(str(chat.id)) is None
    assert registry.trees() == set()
    await asyncio.wait_for(old.service.shutdown_runs(), PATIENCE)
    # Stopping the worker does not reach it any more.
    assert await is_ready(chat)
    assert (await answer_of(chat)).session.status == "busy"
