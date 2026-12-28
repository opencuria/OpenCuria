"""Tests for runs that leave one worker and go on in the next one."""

from __future__ import annotations

import asyncio
import uuid

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.handover import RunPausing
from apps.harness.contracts.runs import EditOptions
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage, HarnessSession
from apps.harness.repositories.run_handover import RunHandoverRepository
from apps.harness.runs.handover import RunHandovers
from apps.harness.runs.run_tree import RunTree
from common.exceptions import ConflictError
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.workers import (
    PATIENCE,
    Office,
    Worker,
    answer_of,
    ask,
    is_ready,
    pending_permission,
    pending_question,
    poll_until,
    question,
    run_of,
    subagent,
    subagent_of,
    transcript,
    work,
)

__all__ = ["office"]
pytestmark = pytest.mark.django_db(transaction=True)


async def _move(office: Office, old: Worker) -> Worker:
    """Replace *old*, whose runs can all leave now, and take them over."""
    new = await office.open()
    await old.send_away()
    await new.handovers.adopt_ready()
    return new


async def test_only_runs_that_can_move_get_a_tree(office: Office) -> None:
    """A subagent moves with the run that waits for it, or neither of them does."""
    worker = await office.open()
    handovers: RunHandovers = worker.handovers
    chat = await office.begin(worker, "prompt", [question("which?")])
    await pending_question(chat)
    below = HarnessSession(parent_id=chat.id)
    assert handovers.tree_for("native", below) is not None
    assert handovers.tree_for("native", below) is handovers.tree_for("native", below)
    assert handovers.tree_for("other", below) is None
    assert handovers.tree_for("other", HarnessSession()) is None
    assert handovers.tree_for("claude", HarnessSession()) is not None
    assert handovers.tree_for("codex", HarnessSession()) is not None
    assert handovers.tree_for("native", HarnessSession(parent_id=uuid.uuid4())) is None
    # A run that starts while the others are to leave is to leave as well.
    handovers.request(delay=600)
    late = handovers.tree_for("native", HarnessSession())
    assert late is not None
    late.gate.begin()
    with pytest.raises(RunPausing):
        await late.gate.rest(asyncio.sleep(5), for_user=True)


async def test_a_run_goes_on_after_the_calls_that_were_running(office: Office) -> None:
    """Its tools end here; everything after them happens in the next worker."""
    old = await office.open()
    first, second = office.place.hold("first"), office.place.hold("second")
    steps = [[work("first"), work("second")], [work("third")]]
    chat = await office.begin(old, "prompt", *steps)
    await poll_until(lambda: office.place.begun["second"])

    new = await office.open()
    old.handovers.request(delay=0)
    first.set()
    await poll_until(lambda: office.place.done["first"])
    assert not await is_ready(chat)
    await new.handovers.adopt_ready()  # There is nothing to take yet.
    second.set()
    await asyncio.wait_for(old.handovers.join(), PATIENCE)
    assert await is_ready(chat)
    assert office.model.asked["prompt", 1] == 0
    await new.handovers.adopt_ready()
    answer = await new.finished(chat)

    assert (answer.finish, answer.error, answer.session.status) == ("stop", "", "idle")
    assert answer.content == "step 0. step 1. prompt done"
    assert answer.tokens["total"] == 45
    assert office.place.begun == {"first": 1, "second": 1, "third": 1}
    assert set(office.model.asked.values()) == {1}
    run = await run_of(chat)
    assert (run.status, run.handover_count, run.worker_id) == ("completed", 1, new.id)
    assert run.handover_state_encrypted == ""


async def test_the_answer_looks_like_one_that_never_moved(office: Office) -> None:
    script = [[work("a"), ask("b #ask"), question("which?")], [work("c")]]

    async def answered(worker: Worker, chat: HarnessSession) -> None:
        gate = await pending_permission(chat)
        await worker.allow(gate)
        asked = await pending_question(chat)
        await worker.reply(asked, "this")

    old = await office.open()
    still = await office.begin(old, "still", *script)
    await answered(old, still)
    expected = await old.finished(still)
    moving = await office.begin(old, "moving", *script)
    await pending_permission(moving)
    await pending_question(moving)
    new = await _move(office, old)
    await answered(new, moving)
    answer = await new.finished(moving)

    assert await transcript(moving) == [
        (kind, state, output.replace("still", "moving"))
        for kind, state, output in await transcript(still)
    ]
    assert (answer.tokens, answer.cost) == (expected.tokens, expected.cost)
    assert answer.content == expected.content.replace("still", "moving")

    # Its frontend heard of one answer: nothing ended when the run left.
    def ends(worker: Worker) -> int:
        return sum(
            event.get("status") == "idle" and event["session_id"] == str(moving.id)
            for event in worker.events
        )

    assert (ends(old), ends(new)) == (0, 1)


async def test_waiting_runs_leave_first_and_the_others_when_it_takes_too_long(
    office: Office,
) -> None:
    old = await office.open()
    quick, slow = office.place.hold("quick"), office.place.hold("slow")
    waiting = await office.begin(old, "waiting", [question("which?")])
    fast = await office.begin(old, "fast", [work("quick")])
    long = await office.begin(old, "long", [work("slow")])
    await pending_question(waiting)
    await poll_until(lambda: len(office.place.begun) == 2)

    await office.open()
    await old.send_away(delay=1.0)
    await poll_until(lambda: is_ready(waiting))
    quick.set()
    assert (await old.finished(fast)).finish == "stop"
    assert (await run_of(fast)).handover_count == 0
    await asyncio.sleep(1.1)
    assert not await is_ready(long)
    slow.set()
    await asyncio.wait_for(old.handovers.join(), PATIENCE)
    assert await is_ready(long)
    assert office.model.asked["long", 1] == 0


@pytest.mark.parametrize("delay", [0, 0.1])
async def test_a_withdrawn_request_keeps_the_runs(office: Office, delay) -> None:
    """Those that would have left later stay as well."""
    old = await office.open()
    held = office.place.hold("long")
    chat = await office.begin(old, "prompt", [work("long")], [work("next")])
    await poll_until(lambda: office.place.begun["long"])
    old.handovers.request(delay=delay)
    old.handovers.withdraw()
    await asyncio.sleep(2 * delay)
    held.set()
    answer = await old.finished(chat)
    assert answer.finish == "stop"
    assert (await run_of(chat)).handover_count == 0


@pytest.mark.parametrize("moment", ["before", "ready", "after"])
async def test_an_answer_counts_whenever_it_is_given(office: Office, moment) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [ask("a"), question("which?")])
    gate, asked = await pending_permission(chat), await pending_question(chat)

    async def answer(worker: Worker) -> None:
        await worker.allow(gate)
        await worker.reply(asked, "this")

    new = await office.open()
    if moment == "before":
        # The run is on its way out: nobody there hears the answer any more.
        old.handovers.request(delay=0)
        await answer(old)
    await old.send_away()
    assert office.place.begun["a"] == (1 if not await is_ready(chat) else 0)
    if moment == "ready":
        await answer(new)
    await new.handovers.adopt_ready()
    if moment == "after":
        await answer(new)
    worker = new if (await run_of(chat)).handover_count else old
    assert (await worker.finished(chat)).finish == "stop"
    assert office.place.done == {"a": 1}
    assert office.model.asked == {("prompt", 0): 1, ("prompt", 1): 1}
    assert "this" in str(office.model.seen["prompt"][-1].content)


async def test_a_subagent_moves_with_the_run_that_waits_for_it(office: Office) -> None:
    old = await office.open()
    office.model.scripts["child"] = [[question("which?")], [work("child-work")]]
    chat = await office.begin(
        old, "prompt", [subagent("child"), work("beside")], [work("after")]
    )
    child = await subagent_of(chat)
    asked = await pending_question(child)
    await poll_until(lambda: office.place.done["beside"])

    new = await _move(office, old)
    newer = await _move(office, new)
    await newer.reply(asked, "this")
    answer = await newer.finished(chat)

    assert (answer.finish, answer.error) == ("stop", "")
    assert (await answer_of(child)).content == "step 0. step 1. child done"
    assert office.place.done == {"beside": 1, "child-work": 1, "after": 1}
    assert set(office.model.asked.values()) == {1}
    assert await HarnessSession.objects.acount() == 2
    assert [
        run.handover_count async for run in HarnessRun.objects.order_by("created_at")
    ] == [2, 2]
    results = [m.content for m in office.model.seen["prompt"] if m.role == "tool"]
    assert "child done" in str(results[0])


async def test_a_subagent_that_works_keeps_its_parent(office: Office) -> None:
    old = await office.open()
    held = office.place.hold("child-work")
    office.model.scripts["child"] = [[work("child-work")]]
    chat = await office.begin(old, "prompt", [subagent("child")])
    await poll_until(lambda: office.place.begun["child-work"])
    new = await office.open()
    old.handovers.request(delay=0)
    await asyncio.sleep(0.05)
    assert not await is_ready(chat)
    held.set()
    await asyncio.wait_for(old.handovers.join(), PATIENCE)
    await new.handovers.adopt_ready()
    assert (await new.finished(chat)).finish == "stop"
    assert office.place.done == {"child-work": 1}
    assert set(office.model.asked.values()) == {1}


# -- what the user asks for while a run moves


async def _user_of(chat: HarnessSession) -> int | None:
    """Return who started the chat's run."""
    run = await HarnessRun.objects.aget(session=chat)
    return run.initiated_by_id


async def _control(worker: Worker, chat: HarnessSession, what: str) -> None:
    """Carry out a control request like the worker's command lane."""
    async with worker.handovers.attending(chat.id):
        if what == "abort":
            await worker.service.abort_run(chat.id)
        elif what == "delete":
            await worker.service.delete_session(chat.id)
        else:
            await worker.service.steer_run(chat, "more", user_id=await _user_of(chat))


@pytest.mark.parametrize("stopping", [False, True], ids=["serving", "stopping"])
@pytest.mark.parametrize("what", ["abort", "delete"])
async def test_a_waiting_run_is_ended_by_the_active_worker(
    office: Office, what, stopping
) -> None:
    """Even by one that is stopping itself: the run does not leave before it."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?"), ask("a")])
    await pending_question(chat)
    await pending_permission(chat)
    new = await office.open()
    await old.send_away()
    if stopping:
        await new.send_away()

    await asyncio.wait_for(_control(new, chat, what), PATIENCE)

    if what == "delete":
        assert not await HarnessSession.objects.filter(id=chat.id).aexists()
        return
    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("aborted", "idle")
    run = await run_of(chat)
    assert (run.status, run.handover_count) == ("interrupted", 1)
    assert office.place.begun == {}
    await new.handovers.adopt_ready()
    assert not new.service.is_running(chat.id)


async def test_a_stopping_worker_holds_the_run_it_fetched_for_a_request(
    office: Office,
) -> None:
    """The request finds it at rest, and it leaves once that is done."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    new = await office.open()
    await old.send_away()
    await new.send_away()
    async with new.handovers.attending(chat.id):
        await asyncio.sleep(0.05)
        assert not await is_ready(chat)
        assert new.service.is_running(chat.id)
    await poll_until(lambda: is_ready(chat))


async def test_a_request_reaches_a_run_that_is_only_about_to_begin(
    office: Office,
) -> None:
    worker = await office.open()
    tree = worker.handovers.tree_for("native", HarnessSession())
    assert tree is not None
    worker.handovers.request(delay=0)
    tree.enter("root")
    tree.gate.end()
    assert tree.gate.leaving


async def test_a_steer_reaches_a_waiting_run(office: Office) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    asked = await pending_question(chat)
    new = await office.open()
    await old.send_away()
    await _control(new, chat, "steer")
    await new.reply(asked, "this")
    assert (await new.finished(chat)).finish == "stop"
    assert "more" in [m.content for m in office.model.seen["prompt"]]


async def test_a_steer_the_run_did_not_take_travels_and_can_be_withdrawn(
    office: Office,
) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    asked = await pending_question(chat)
    sender = await _user_of(chat)
    kept = await old.service.steer_run(chat, "kept", user_id=sender)
    withdrawn = await old.service.steer_run(chat, "withdrawn", user_id=sender)
    new = await _move(office, old)
    pending = new.service.list_pending_steers(chat.id)
    assert [steer.content for steer in pending] == ["kept", "withdrawn"]
    async with new.handovers.attending(chat.id):
        assert withdrawn is not None
        await new.service.withdraw_steer(chat, withdrawn.id)
    await new.reply(asked, "this")
    await new.finished(chat)
    seen = [m.content for m in office.model.seen["prompt"]]
    assert "kept" in seen
    assert "withdrawn" not in seen
    assert kept is not None


async def test_only_the_active_worker_controls_a_waiting_run(office: Office) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    new = await office.open()
    await old.send_away()
    old.service.run_registry.request_abort(str(chat.id))
    with pytest.raises(ConflictError):
        await _control(old, chat, "abort")
    # What was announced there does not hit the run if it comes back.
    assert not old.service.run_registry.is_aborted(str(chat.id))
    assert await is_ready(chat)
    await _control(new, chat, "abort")
    assert (await answer_of(chat)).finish == "aborted"


async def test_a_control_request_keeps_a_run_here_until_it_is_done(
    office: Office,
) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    async with old.handovers.attending(chat.id):
        old.handovers.request(delay=0)
        await asyncio.sleep(0.05)
        assert not await is_ready(chat)
    await poll_until(lambda: is_ready(chat))


async def test_a_control_request_waits_for_a_run_on_its_way_out(
    office: Office, monkeypatch
) -> None:
    """It is then carried out by whoever continues the run."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    storing, go_on = asyncio.Event(), asyncio.Event()
    depart = RunTree.depart

    async def slowly(self, key, run, store):
        storing.set()
        await go_on.wait()
        await depart(self, key, run, store)

    monkeypatch.setattr(RunTree, "depart", slowly)
    new = await office.open()
    old.handovers.request(delay=0)
    await storing.wait()
    abort = asyncio.create_task(_control(old, chat, "abort"))
    await asyncio.sleep(0.05)
    assert not abort.done()
    go_on.set()
    with pytest.raises(ConflictError):
        await abort
    await _control(new, chat, "abort")
    assert (await answer_of(chat)).finish == "aborted"


@pytest.mark.parametrize("request_kind", ["start", "edit"])
async def test_a_message_that_meets_the_adoption_leaves_the_run_alone(
    office: Office, monkeypatch, request_kind: str
) -> None:
    """It was prepared before this worker took the run and sees it afterwards."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    asked = await pending_question(chat)
    first = await HarnessMessage.objects.aget(session=chat, role="user")
    new = await office.open()
    await old.send_away()
    runs = new.service.run_service_for_engine()
    prepare_session = runs.prepare_session

    async def after_the_adoption(*args):
        await new.handovers.adopt_ready()
        return await prepare_session(*args)

    monkeypatch.setattr(runs, "prepare_session", after_the_adoption)
    message = (
        new.service.start_run(chat, "another", office.options(chat))
        if request_kind == "start"
        else new.service.edit_user_message(
            chat.id,
            message_id=first.id,
            prompt="another",
            options=EditOptions(user_id=office.workspace.created_by_id),
        )
    )
    with pytest.raises(ConflictError, match="already has an active run"):
        await message
    assert (await run_of(chat)).status == "running"
    await new.reply(asked, "this one")
    assert (await new.finished(chat)).finish == "stop"


async def test_an_adoption_that_fails_leaves_the_run_for_another_try(
    office: Office, monkeypatch
) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    other = await office.begin(old, "other", [question("which?")])
    await pending_question(chat)
    await pending_question(other)
    new = await office.open()
    await old.send_away()
    adopt, refused = RunHandoverRepository.adopt, [ConflictError, ValueError]

    def failing(worker_id, tokens):
        if refused:
            raise refused.pop()("no")
        return adopt(worker_id, tokens)

    monkeypatch.setattr(RunHandoverRepository, "adopt", staticmethod(failing))
    await new.handovers.adopt_ready()
    assert await is_ready(chat)
    assert await is_ready(other)
    assert new.service.run_registry.trees() == set()
    await new.handovers.adopt_ready()
    assert {(await run_of(c)).handover_count for c in (chat, other)} == {1}


async def test_a_run_whose_adoption_failed_can_still_be_stopped(
    office: Office, monkeypatch
) -> None:
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    await pending_question(chat)
    new = await office.open()
    await old.send_away()
    adopt = RunHandoverRepository.adopt
    monkeypatch.setattr(RunHandoverRepository, "adopt", staticmethod(lambda *_a: False))
    with pytest.raises(ConflictError):
        await _control(new, chat, "abort")
    monkeypatch.setattr(RunHandoverRepository, "adopt", staticmethod(adopt))
    await _control(new, chat, "abort")
    assert (await run_of(chat)).status == "interrupted"
    assert await sync_to_async(RunHandoverRepository.list_ready_roots)() == []
