"""Tests for the worker that continues a run, or says why it cannot."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, time
from typing import Any

import pytest
from asgiref.sync import sync_to_async

from apps.harness.contracts.handover import HandoverStateError
from apps.harness.models.commands import ExecutionWorkerState, HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.provider_turns import ProviderTurn
from apps.harness.models.sessions import HarnessSession
from apps.harness.runs.resumption import RunResumption
from apps.harness.runs.run_tree import RunTree
from apps.scheduled_tasks.models import ScheduledTask, ScheduledTaskRun
from apps.scheduled_tasks.services.tasks import ScheduledTaskService
from common.utils import decrypt_value, encrypt_value
from tests.apps.harness.runs.handover_fixtures import office
from tests.apps.harness.support.workers import (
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
    work,
)

__all__ = ["office"]
pytestmark = pytest.mark.django_db(transaction=True)

UNREADABLE = str(HandoverStateError())


async def _damage(chat: HarnessSession, how: str) -> None:
    """Change the stored state so that this release cannot continue from it."""
    row = await run_of(chat)
    if how == "cut off":
        stored = row.handover_state_encrypted[:-20]
    else:
        state = json.loads(decrypt_value(row.handover_state_encrypted))
        change: dict[str, Any] = {
            "newer version": {"v": 2},
            "other engine": {"engine": "claude"},
            "without its run": {"run": None},
        }[how]
        stored = encrypt_value(json.dumps({**state, **change}))
    await HarnessRun.objects.filter(id=row.id).aupdate(handover_state_encrypted=stored)


async def _scheduled(office: Office, chat: HarnessSession) -> ScheduledTask:
    """Make the chat's answer the one of a scheduled task."""
    answer = await answer_of(chat)
    task = await ScheduledTask.objects.acreate(
        organization_id=chat.organization_id,
        owner_id=office.workspace.created_by_id,
        workspace=office.workspace,
        name="Daily",
        prompt="prompt",
        recurrence="daily",
        local_time=time(9),
        next_run_at=datetime(2030, 1, 1, tzinfo=UTC),
    )
    await ScheduledTaskRun.objects.acreate(
        scheduled_task=task,
        scheduled_for=datetime(2025, 1, 1, tzinfo=UTC),
        status=ScheduledTaskRun.Status.RUNNING,
        session=chat,
        assistant_message=answer,
    )
    return task


async def _waiting(office: Office, *steps: Any) -> tuple[HarnessSession, Worker]:
    """Return a chat whose run waits, and the worker that is to continue it."""
    old = await office.open()
    chat = await office.begin(old, "prompt", *steps)
    await pending_question(chat)
    new = await office.open()
    await old.send_away()
    assert await is_ready(chat)
    return chat, new


@pytest.mark.parametrize(
    "how", ["cut off", "newer version", "other engine", "without its run"]
)
async def test_a_state_nobody_can_read_ends_the_run_with_a_reason(
    office: Office, how
) -> None:
    chat, new = await _waiting(office, [question("which?"), work("beside")])
    task = await _scheduled(office, chat)
    await _damage(chat, how)
    await new.handovers.adopt_ready()

    answer = await answer_of(chat)
    assert (answer.finish, answer.error) == ("aborted", UNREADABLE)
    assert answer.session.status == "idle"
    run = await run_of(chat)
    assert (run.status, run.handover_status) == ("interrupted", "")
    assert run.handover_state_encrypted == ""
    turn = await ProviderTurn.objects.aget(assistant_message=answer)
    assert (turn.active, turn.holder_tokens) == (False, [])
    # The question nobody waits for is off the table, and the chat says so.
    assert not await QuestionRequest.objects.filter(status="pending").aexists()
    assert any(event.get("status") == "idle" for event in new.events)
    [occurrence] = await sync_to_async(ScheduledTaskService().list_runs)(task)
    assert occurrence.status == ScheduledTaskRun.Status.INTERRUPTED
    assert occurrence.error == UNREADABLE

    # The user can send the message again.
    await new.service.start_run(answer.session, "again", office.options(chat))
    assert (await new.finished(chat)).finish == "stop"
    assert office.place.done == {"beside": 1}


async def test_a_tree_ends_as_a_whole_when_one_state_cannot_be_read(
    office: Office,
) -> None:
    office.model.scripts["child"] = [[question("which?")]]
    old = await office.open()
    chat = await office.begin(old, "prompt", [subagent("child")])
    child = await subagent_of(chat)
    await pending_question(child)
    new = await office.open()
    await old.send_away()
    await _damage(child, "cut off")
    await new.handovers.adopt_ready()
    for session in (chat, child):
        answer = await answer_of(session)
        assert (answer.error, answer.session.status) == (UNREADABLE, "idle")
    assert not await HarnessRun.objects.filter(handover_status="ready").aexists()


async def test_a_subagent_nobody_waits_for_ends(office: Office) -> None:
    """Its parent was ended meanwhile, so nobody would take its result."""
    office.model.scripts["child"] = [[question("which?")]]
    old = await office.open()
    chat = await office.begin(old, "prompt", [subagent("child")])
    child = await subagent_of(chat)
    await pending_question(child)
    new = await office.open()
    await old.send_away()
    await HarnessRun.objects.filter(session=chat).aupdate(
        status="interrupted", handover_status=""
    )
    await new.handovers.adopt_ready()
    assert (await answer_of(child)).error == UNREADABLE
    assert (await run_of(child)).status == "interrupted"


async def test_a_worker_continues_the_runs_it_gave_away_itself(office: Office) -> None:
    """An update that is given up makes the old worker the active one again."""
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")], [work("after")])
    asked = await pending_question(chat)
    await old.send_away()
    old.handovers.withdraw()
    await old.handovers.adopt_ready()
    await old.reply(asked, "this")
    assert (await old.finished(chat)).finish == "stop"
    assert office.place.done == {"after": 1}
    assert (await run_of(chat)).handover_count == 1


async def test_a_worker_forgets_a_run_before_it_takes_it_again(
    office: Office, monkeypatch
) -> None:
    given_away, go_on = asyncio.Event(), asyncio.Event()
    depart = RunTree.depart

    async def slowly(self, key, run, store):
        await depart(self, key, run, store)
        given_away.set()
        await go_on.wait()

    monkeypatch.setattr(RunTree, "depart", slowly)
    old = await office.open()
    chat = await office.begin(old, "prompt", [question("which?")])
    asked = await pending_question(chat)
    old.handovers.request(delay=0)
    await given_away.wait()
    old.handovers.withdraw()
    adopting = asyncio.create_task(old.handovers.adopt_ready())
    await asyncio.sleep(0.05)
    assert await is_ready(chat)
    go_on.set()
    await adopting
    await old.reply(asked, "this")
    assert (await old.finished(chat)).finish == "stop"
    assert (await run_of(chat)).handover_count == 1


async def test_a_run_goes_on_without_a_subagent_that_was_deleted(
    office: Office,
) -> None:
    office.model.scripts["child"] = [[question("which?")]]
    old = await office.open()
    chat = await office.begin(old, "prompt", [subagent("child")], [work("after")])
    child = await subagent_of(chat)
    await pending_question(child)
    new = await office.open()
    await old.send_away()
    await HarnessSession.objects.filter(id=child.id).adelete()
    await new.handovers.adopt_ready()
    assert (await new.finished(chat)).finish == "stop"
    assert office.place.done == {"after": 1}
    [result] = [
        str(message.content)
        for message in office.model.seen["prompt"]
        if message.role == "tool" and "work" not in str(message.content)
    ][:1]
    assert "deleted" in result


async def test_the_answer_shows_the_recordings_of_every_worker(office: Office) -> None:
    chat, new = await _waiting(office, [question("which?")])
    row = await run_of(chat)
    state = json.loads(decrypt_value(row.handover_state_encrypted))
    state["run"]["recordings"] = ["/workspace/first.mp4"]
    await HarnessRun.objects.filter(id=row.id).aupdate(
        handover_state_encrypted=encrypt_value(json.dumps(state))
    )
    await new.handovers.adopt_ready()
    await new.send_away()
    last = await office.open()
    await last.handovers.adopt_ready()
    await last.reply(await pending_question(chat), "this")
    answer = await last.finished(chat)
    assert answer.content.count("(/workspace/first.mp4)") == 1
    assert (await run_of(chat)).handover_count == 2


async def test_a_run_waits_until_a_worker_is_active(office: Office) -> None:
    chat, new = await _waiting(office, [question("which?")])
    workers = HarnessExecutionHeartbeat.objects.filter(owner_id=new.id)
    await workers.aupdate(state=ExecutionWorkerState.STANDBY)
    await new.handovers.adopt_ready()
    assert await is_ready(chat)
    assert new.service.run_registry.trees() == set()
    await workers.aupdate(state=ExecutionWorkerState.ACTIVE)
    await new.handovers.adopt_ready()
    assert not await is_ready(chat)


async def test_a_run_that_does_not_wait_is_left_alone(office: Office) -> None:
    worker = await office.open()
    chat = await office.begin(worker, "prompt", [question("which?")])
    await pending_question(chat)
    resumption: RunResumption = worker.handovers.ports.resumption()
    assert await resumption.list_waiting() == []
    tree = RunTree()
    await resumption.adopt(chat.id, tree)
    assert worker.service.run_registry.get_tree(str(chat.id)) is not tree
    assert (await run_of(chat)).handover_count == 0


async def test_a_run_goes_on_with_the_settings_it_began_with(office: Office) -> None:
    """What the user chose for the next message meanwhile stays chosen."""
    chat, new = await _waiting(office, [question("which?")])
    await HarnessSession.objects.filter(id=chat.id).aupdate(
        model="another-model", mode="plan"
    )
    office.model.used.clear()
    await new.handovers.adopt_ready()
    await new.reply(await pending_question(chat), "this")
    answer = await new.finished(chat)
    assert office.model.used == {"prompt": "fake-model"}
    assert (answer.session.model, answer.session.mode) == ("another-model", "plan")


async def test_a_run_of_a_gone_worker_that_was_adopted_is_recovered_like_any(
    office: Office,
) -> None:
    """The state is used once: a worker that dies afterwards interrupts the run."""
    chat, new = await _waiting(office, [question("which?")])
    await new.handovers.adopt_ready()
    row = await run_of(chat)
    assert (row.worker_id, row.handover_state_encrypted) == (new.id, "")
    newer = await office.open()
    await newer.service.run_service_for_engine().recover(row, None)
    answer = await answer_of(chat)
    assert (answer.finish, answer.session.status) == ("aborted", "idle")
    # The worker that is not quite dead notices and leaves the answer alone.
    await poll_until(lambda: not new.service.is_running(chat.id))
    assert (await answer_of(chat)).error == answer.error
