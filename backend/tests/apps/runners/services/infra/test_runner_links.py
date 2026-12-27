"""Tests for following the connections of runners."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from django.db import OperationalError
from django.utils import timezone

from apps.runners.exceptions import RunnerOfflineError
from apps.runners.services.infra import runner_links
from tests.support.runner_links import RunnerRow


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    """Look at the rows often, and at once for a decision."""
    monkeypatch.setattr(runner_links, "WATCH_SECONDS", 0.05)
    monkeypatch.setattr(runner_links, "_FRESH_SECONDS", 0.05)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


async def test_a_connected_runner_is_ready_without_a_read():
    runner = RunnerRow()
    link = runner.links.link(runner.read())
    assert await link.ready() == link.revision
    assert link.connected
    assert link.resumes
    assert link.connection.process_epoch == "process-1"
    assert runner.reads == 0


async def test_an_away_runner_is_waited_for():
    runner = RunnerRow()
    runner.disconnect()
    link = runner.links.link(runner.read())
    waiting = asyncio.create_task(link.ready())
    await asyncio.sleep(0.12)
    assert not waiting.done()

    runner.connect("process-2")

    revision = await asyncio.wait_for(waiting, 1)
    assert revision == link.revision > 0
    assert link.connection.process_epoch == "process-2"


async def test_a_reconnect_is_noticed_without_any_message(monkeypatch):
    """No process relies on hearing of it: the rows tell."""
    runner = RunnerRow()
    link = runner.links.link(runner.read())
    monkeypatch.setattr(runner.links, "refresh", lambda: None)
    with link.watched():
        revision = await link.ready()
        runner.connect()
        assert await link.changed(revision, within=1)


@pytest.mark.parametrize("deleted", [False, True])
async def test_a_runner_that_stays_away_is_gone(deleted):
    runner = RunnerRow()
    runner.disconnect()
    link = runner.links.link(runner.read())
    waiting = asyncio.create_task(link.ready())
    await asyncio.sleep(0.02)
    if deleted:
        runner.deleted = True
    else:
        runner.disconnect(seconds_ago=301)
    with pytest.raises(RunnerOfflineError):
        await asyncio.wait_for(waiting, 1)


async def test_a_jump_of_the_clock_ends_nobodys_grace():
    """Lost just now, although the wall clock says that it was an hour ago."""
    runner = RunnerRow()
    link = runner.links.link(runner.read())
    with link.watched():
        runner.disconnect()
        runner.row.disconnected_at = timezone.now() - timedelta(hours=1)
        await asyncio.sleep(0.12)
        assert not link.connected
        waiting = asyncio.create_task(link.ready())
        await asyncio.sleep(0.12)
        assert not waiting.done()

        runner.passed += 300
        with pytest.raises(RunnerOfflineError):
            await asyncio.wait_for(waiting, 1)


async def test_a_runner_before_1_0_is_gone_with_its_connection():
    runner = RunnerRow(resumes=False)
    link = runner.links.link(runner.read())
    assert not link.resumes
    runner.disconnect()
    link.observe(runner.read())
    with pytest.raises(RunnerOfflineError):
        await asyncio.wait_for(link.ready(), 1)


async def test_nobody_is_gone_without_a_fresh_row():
    """A decision made on what was read long ago would end running work."""
    runner = RunnerRow()
    runner.disconnect(seconds_ago=301)
    link = runner.links.link(runner.read())
    await asyncio.sleep(0.06)
    runner.outage = OperationalError("the database is away")
    waiting = asyncio.create_task(link.ready())
    await asyncio.sleep(0.2)
    assert not waiting.done()

    runner.connect()
    runner.outage = None
    assert await asyncio.wait_for(waiting, 3) == link.revision


async def test_waiting_ends_early_for_something_else():
    runner = RunnerRow()
    runner.disconnect()
    link = runner.links.link(runner.read())
    other: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    waiting = asyncio.create_task(link.ready(other))
    await asyncio.sleep(0)
    other.set_result(None)
    await asyncio.wait_for(waiting, 1)
    assert not link.connected
    with link.watched():
        assert not await link.changed(link.revision, other)
        assert not await link.changed(link.revision, within=0.01)


async def test_missed_messages_are_a_new_revision():
    runner = RunnerRow()
    link = runner.links.link(runner.read())
    with link.watched():
        revision = await link.ready()
        runner.links.interrupted()
        assert await link.changed(revision, within=1)
        assert link.connected


async def test_nothing_is_read_once_nobody_waits(monkeypatch):
    monkeypatch.setattr(runner_links, "WATCH_SECONDS", 0.01)
    runner = RunnerRow()
    link = runner.links.link(runner.read())
    with link.watched(), link.watched():
        await asyncio.sleep(0.05)
        assert runner.reads
    await asyncio.sleep(0.05)
    reads = runner.reads
    await asyncio.sleep(0.05)
    assert runner.reads == reads
    with link.watched():
        await asyncio.sleep(0.05)
    assert runner.reads > reads


async def test_one_read_serves_all_links():
    runner = RunnerRow()
    links = [runner.links.link(runner.read()) for _ in range(20)]
    waiting = [asyncio.create_task(_next_change(link)) for link in links]
    await asyncio.sleep(0)
    reads = runner.reads
    runner.connect()
    await asyncio.wait_for(asyncio.gather(*waiting), 1)
    assert runner.reads <= reads + 2


async def _next_change(link: runner_links.RunnerLink) -> None:
    with link.watched():
        assert await link.changed(link.revision, within=1)


async def test_reaching_the_current_session():
    runner = RunnerRow()
    link = runner.links.link(runner.read())
    revision = link.revision
    assert link.reach(row := runner.read()) is row
    assert link.revision == revision
    runner.connect()
    assert link.reach(runner.read()).sid == link.connection.sid == runner.row.sid
    assert link.revision == revision + 1
    runner.disconnect()
    with pytest.raises(RunnerOfflineError):
        link.reach(runner.read())
    assert not link.connected


async def test_replies_are_confirmed_to_resuming_runners_only():
    for resumes in (True, False):
        runner = RunnerRow(resumes=resumes)
        runner.links.link(runner.read()).acknowledge("request")
        await asyncio.sleep(0)
        assert runner.acknowledged == (["request"] if resumes else [])


async def test_a_failed_confirmation_harms_nobody():
    runner = RunnerRow()
    # Fails the assertion of the fake.
    runner.links.link(RunnerRow().read()).acknowledge("request")
    await asyncio.sleep(0)
    assert runner.acknowledged == []


def test_a_refresh_reaches_the_links_of_all_event_loops():
    runner = RunnerRow()

    async def wait() -> bool:
        link = runner.links.link(runner.read())
        with link.watched():
            revision = await link.ready()
            asyncio.get_running_loop().call_later(0.01, runner.connect)
            return await link.changed(revision, within=1)

    assert asyncio.run(wait())
    # The first loop is closed by now; refreshing it is harmless.
    assert asyncio.run(wait())
    runner.links.interrupted()
