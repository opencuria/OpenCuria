"""Runs that go on in another process than the one they began in."""

from __future__ import annotations

import signal

import pytest
from asgiref.sync import sync_to_async

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.interactions import QuestionRequest
from apps.harness.models.sessions import HarnessMessage, HarnessPart
from apps.harness.repositories.run_handover import RunHandoverRepository
from common.exceptions import ServiceUnavailableError
from tests.apps.harness.execution.process_fixtures import (
    PATIENCE,
    Installation,
    owner_of,
)
from tests.apps.harness.support.helpers import acreate_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
async def installation(tmp_path):
    installation = Installation(tmp_path, HarnessCommandClient(interval=0.02))
    yield installation
    await installation.close()


async def _run_of(message: HarnessMessage) -> HarnessRun:
    return await HarnessRun.objects.aget(assistant_message=message)


async def _question_parts(message: HarnessMessage) -> list[tuple[str, bool]]:
    parts = HarnessPart.objects.filter(message=message, type="tool")
    return [(part.state, "this" in part.output) async for part in parts]


async def test_an_update_takes_the_waiting_runs_along(harness_workspace, installation):
    """The old worker ends at once; the answer reaches the run in the new one."""
    session = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    message = await installation.begin(session, "one", question="which?")
    question = await installation.asked(session)

    new = await installation.start("r2")
    new_id = await new.reach("active")
    assert await old.end() == 0
    await installation.reply(question, "this")
    installation.finish("one")
    assert await installation.settled(message) == ("stop", "", "idle")

    run = await _run_of(message)
    assert (run.worker_id, run.handover_count) == (new_id, 1)
    assert run.handover_state_encrypted == ""
    assert await _question_parts(message) == [("completed", True)]
    assert await QuestionRequest.objects.acount() == 1
    await message.arefresh_from_db()
    assert message.content.endswith("done")


async def test_a_restart_of_the_only_worker_interrupts_no_run(
    harness_workspace, installation
):
    """``docker compose restart``: nobody serves for a while, nothing is lost."""
    session = await acreate_session(harness_workspace)
    worker = await installation.start("r1")
    message = await installation.begin(session, "one", question="which?")
    question = await installation.asked(session)

    worker.process.terminate()
    assert await worker.end() == 0
    run = await _run_of(message)
    assert (run.handover_status, run.worker_id) == ("ready", None)
    assert run.handover_state_encrypted != ""
    waiting = await sync_to_async(RunHandoverRepository.list_ready_roots)()
    assert waiting == [session.id]
    with pytest.raises(ServiceUnavailableError):
        await installation.reply(question, "too early")

    again = await installation.start("r1")
    await installation.reply(question, "this")
    installation.finish("one")
    assert await installation.settled(message) == ("stop", "", "idle")
    assert (await _run_of(message)).handover_count == 1
    assert await _question_parts(message) == [("completed", True)]
    again.process.terminate()
    assert await again.end() == 0


async def test_a_waiting_run_can_be_stopped_right_after_the_restart(
    harness_workspace, installation
):
    """Whether or not the new worker has taken it over already."""
    session = await acreate_session(harness_workspace)
    worker = await installation.start("r1")
    message = await installation.begin(session, "one", question="which?")
    await installation.asked(session)
    worker.process.terminate()
    assert await worker.end() == 0

    await installation.start("r1")
    assert (await installation.api.abort_run(session.id)).id == session.id
    assert await installation.settled(message) == (
        "aborted",
        "aborted by user",
        "idle",
    )
    assert not await QuestionRequest.objects.filter(status="pending").aexists()


async def test_a_worker_killed_after_it_took_a_run_over_does_not_strand_it(
    harness_workspace, installation
):
    """The state was used: the run ends like any whose worker died."""
    session = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    message = await installation.begin(session, "one", question="which?")
    await installation.asked(session)
    new = await installation.start("r2")
    new_id = await new.reach("active")

    async def adopted() -> bool:
        return await owner_of(message) == new_id

    await poll_until(adopted, within=PATIENCE, interval=0.05)
    assert await old.end() == 0
    new.process.send_signal(signal.SIGKILL)
    await new.end()
    await installation.start("r2")
    finish, error, status = await installation.settled(message)
    assert (finish, status) == ("aborted", "idle")
    assert error
