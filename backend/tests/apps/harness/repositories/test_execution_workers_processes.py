"""Several real execution workers that die, freeze or lose their database."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import uuid
from collections.abc import AsyncGenerator, Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg2
import pytest
from asgiref.sync import sync_to_async
from django.db import connection, connections

from apps.harness.execution.commands import HarnessCommandClient
from apps.harness.models.commands import HarnessCommand, HarnessExecutionHeartbeat
from apps.harness.models.engine_runs import HarnessRun
from apps.harness.models.sessions import HarnessMessage
from apps.harness.repositories.engine_runs import INTERRUPTED_ERROR
from apps.harness.repositories.execution_workers import (
    ExecutionWorkerRepository as Workers,
)
from apps.harness.runs.recovery import RESTARTED_ERROR
from tests.apps.harness.execution.process_fixtures import (
    Installation,
    everything_written,
    owner_of,
)
from tests.apps.harness.support.helpers import acreate_session, poll_until

pytestmark = pytest.mark.django_db(transaction=True)

LOST = ("aborted", INTERRUPTED_ERROR, "idle")


@pytest.fixture
async def installation(tmp_path):
    installation = Installation(tmp_path, HarnessCommandClient(interval=0.02))
    yield installation
    await installation.close()


async def _active() -> list[uuid.UUID]:
    return [
        row.owner_id
        async for row in HarnessExecutionHeartbeat.objects.filter(state="active")
    ]


async def test_of_workers_started_at_once_one_works_and_the_others_end(
    harness_workspace, installation
):
    """Whoever joins last wins; the losers have nothing to do and exit 0."""
    session = await acreate_session(harness_workspace)
    workers = [await installation.spawn(f"r{number}") for number in range(3)]
    async with asyncio.timeout(60):
        done = 0
        while done < 2:
            assert len(await _active()) <= 1
            done = sum(worker.process.returncode is not None for worker in workers)
            await asyncio.sleep(0.05)
    assert sorted(str(worker.process.returncode) for worker in workers) == [
        "0",
        "0",
        "None",
    ]
    (winner,) = await _active()
    message = await installation.begin(session, "one")
    assert await owner_of(message) == winner


async def test_racing_activations_leave_one_active_worker(
    harness_workspace, installation
):
    """However often the installer changes its mind, new runs have one owner."""
    first = await acreate_session(harness_workspace)
    second = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    await installation.begin(first, "one")
    new = await installation.start("r2")
    await installation.begin(second, "two")
    await old.reach("draining")

    def activate(number: int) -> None:
        try:
            Workers.activate(f"r{1 + number % 2}")
            Workers.pause(60)
            Workers.resume()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(activate, number) for number in range(40)]
        while not all(future.done() for future in futures):
            assert len(await _active()) == 1
        for future in futures:
            future.result()
    (winner,) = await _active()
    sessions = [await acreate_session(harness_workspace) for _ in range(3)]
    for number, session in enumerate(sessions):
        message = await installation.begin(session, f"after-{number}")
        assert await owner_of(message) == winner
    assert {old.process.returncode, new.process.returncode} == {None}


@pytest.mark.parametrize("successor_first", [True, False])
async def test_the_runs_of_a_killed_worker_end_and_their_chats_go_on(
    harness_workspace, installation, successor_first
):
    """SIGKILL while it drains, or while it is the only worker there is."""
    session = await acreate_session(harness_workspace)
    dead = await installation.start("r1")
    message = await installation.begin(session, "one")
    if successor_first:
        await installation.start("r2")
        await dead.reach("draining")
    dead.process.kill()
    assert await dead.end() == -signal.SIGKILL
    if not successor_first:
        await installation.start("r2")
    assert await installation.settled(message) == LOST
    assert await dead.row() is None
    again = await installation.begin(session, "two")
    installation.finish("two")
    assert await installation.settled(again) == ("stop", "", "idle")


async def test_a_frozen_worker_writes_nothing_once_its_run_was_settled(
    harness_workspace, installation
):
    """It stops in the middle of an answer and wakes up when all is over."""
    session = await acreate_session(harness_workspace)
    frozen = await installation.start("r1")
    message = await installation.begin(session, "one")
    await installation.start("r2")
    await frozen.reach("draining")
    frozen.process.send_signal(signal.SIGSTOP)
    assert await installation.settled(message) == LOST
    # The chat is free although the old process still exists.
    again = await installation.begin(session, "two")
    installation.finish("two")
    assert await installation.settled(again) == ("stop", "", "idle")
    before = await everything_written(session)

    frozen.process.send_signal(signal.SIGCONT)

    assert await frozen.end() == 0
    assert await everything_written(session) == before
    assert await frozen.row() is None


async def test_a_frozen_active_worker_is_replaced_and_ends_when_it_wakes_up(
    harness_workspace, installation
):
    """The one that stands by takes over; the frozen one never works again."""
    session = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    active = await installation.start("r2")
    assert await old.end() == 0
    standby = await installation.start("r1", state="standby")
    message = await installation.begin(session, "one")
    active.process.send_signal(signal.SIGSTOP)
    owner = await standby.reach("active")
    assert await installation.settled(message) == LOST
    active.process.send_signal(signal.SIGCONT)
    assert await active.end() == 0
    assert await _active() == [owner]
    # The release that died does not take the work back when it is started again.
    await installation.start("r2", state="standby")
    assert await _active() == [owner]


async def test_a_worker_stopped_in_order_gets_the_work_back(
    harness_workspace, installation
):
    """A restarted container of the current release, with the old one still there."""
    session = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    active = await installation.start("r2")
    assert await old.end() == 0
    standby = await installation.start("r1", state="standby")
    active.process.terminate()
    assert await active.end() == 0
    await standby.reach("active")
    again = await installation.start("r2")
    assert await standby.end() == 0
    message = await installation.begin(session, "one")
    assert await owner_of(message) == await again.reach("active")


async def test_a_stop_ends_the_runs_and_the_process_in_time(
    harness_workspace, installation
):
    """SIGTERM without another worker: a defined end, not a lost run."""
    session = await acreate_session(harness_workspace)
    worker = await installation.start("r1")
    message = await installation.begin(session, "one")
    worker.process.terminate()
    assert await asyncio.wait_for(worker.end(), 20) == 0
    assert await installation.settled(message) == (
        "error",
        "Run interrupted unexpectedly",
        "idle",
    )
    assert await _active() == []


@contextlib.asynccontextmanager
async def _outage() -> AsyncGenerator[None]:
    """Take the test's database away from everybody, as its restart does."""
    settings = connection.settings_dict
    server = psycopg2.connect(
        host=settings["HOST"],
        port=settings["PORT"],
        user=settings["USER"],
        password=settings["PASSWORD"],
        dbname="postgres",
    )
    server.autocommit = True
    name = settings["NAME"]
    try:
        with server.cursor() as cursor:
            cursor.execute(f'ALTER DATABASE "{name}" ALLOW_CONNECTIONS false')
            cursor.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s",
                [name],
            )
            try:
                yield
            finally:
                cursor.execute(f'ALTER DATABASE "{name}" ALLOW_CONNECTIONS true')
    finally:
        server.close()
        # The connections of the test's event loop and of sync_to_async.
        connections.close_all()
        await sync_to_async(connections.close_all)()


@pytest.fixture
def reconnecting() -> Iterator[None]:
    """Let the cleanup of a test with an outage open a connection of its own."""
    yield
    connections.close_all()


@pytest.mark.usefixtures("reconnecting")
async def test_a_database_outage_looks_like_no_dead_worker(
    harness_workspace, installation
):
    """Both workers live on, and every run has an end the user can see."""
    first = await acreate_session(harness_workspace)
    second = await acreate_session(harness_workspace)
    old = await installation.start("r1")
    draining = await installation.begin(first, "one")
    new = await installation.start("r2")
    old_id = await old.reach("draining")
    active = await installation.begin(second, "two")
    async with _outage():
        await asyncio.sleep(6)  # Longer than a worker may be silent.
    new_id = await new.reach("active")
    installation.finish("one")
    installation.finish("two")
    for message in (draining, active):
        finish, error, status = await installation.settled(message)
        assert (finish, status) in {("stop", "idle"), ("error", "idle")}
        assert error not in {INTERRUPTED_ERROR, RESTARTED_ERROR}
    assert await old.end() == 0
    assert await owner_of(draining) == old_id
    assert await _active() == [new_id]
    third = await acreate_session(harness_workspace)
    message = await installation.begin(third, "three")
    installation.finish("three")
    assert await installation.settled(message) == ("stop", "", "idle")


async def test_no_request_is_lost_or_done_twice_during_the_switch(
    harness_workspace, installation
):
    """Users keep starting, steering and stopping while the release changes."""
    sessions = [await acreate_session(harness_workspace) for _ in range(12)]
    old = await installation.start("r1")
    messages: list[HarnessMessage] = []

    async def use(number: int) -> None:
        session = sessions[number]
        message = await installation.begin(session, f"run-{number}")
        messages.append(message)
        await installation.api.steer_run(session, "more")
        await installation.api.abort_run(session.id)

    async def keep_using() -> None:
        for number in range(len(sessions)):
            await use(number)

    using = asyncio.create_task(keep_using())
    await poll_until(lambda: len(messages) >= 2, within=30)
    new = await installation.start("r2")
    await using
    assert await old.end() == 0
    outcomes = [await installation.settled(message) for message in messages]
    assert outcomes == [("aborted", "aborted by user", "idle")] * len(sessions)
    # No start was carried out twice, and no steer outlived its stop.
    prompts = [
        message.content
        async for message in HarnessMessage.objects.filter(role="user").order_by(
            "created_at"
        )
    ]
    assert prompts == [f"run-{number}" for number in range(len(sessions))]
    assert await HarnessRun.objects.acount() == len(sessions)
    assert not await HarnessCommand.objects.exclude(state="completed").aexists()
    owners = {
        run.worker_id async for run in HarnessRun.objects.all().order_by("created_at")
    }
    assert await new.reach("active") in owners
    assert len(owners) == 2
