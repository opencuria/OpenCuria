"""Tests for requests that outlive the runner's connection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import pytest
from django.db import InterfaceError, OperationalError

from apps.runners.exceptions import RunnerOfflineError
from apps.runners.services.infra import runner_links, runner_requests
from apps.runners.services.infra.runner_requests import (
    RunnerRequest,
    exchange,
    explain_interruption,
)
from tests.support.runner_links import RunnerRow


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    monkeypatch.setattr(runner_links, "WATCH_SECONDS", 0.02)
    monkeypatch.setattr(runner_links, "_FRESH_SECONDS", 0.02)
    monkeypatch.setattr(runner_requests, "RETRY_SECONDS", 0.02)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


class Exchange:
    """One request and the runner's side of it."""

    def __init__(self, *, resumes: bool = True, patience: float = 10) -> None:
        self.runner = RunnerRow(resumes=resumes)
        self.sent: list[str] = []
        self._sending = asyncio.Condition()
        self.on_send: Callable[[], None] = lambda: None
        self.received = 0
        self.reply: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self.request = RunnerRequest(
            "request", self._send, self.reply, patience, lambda: self.received
        )
        self.link = self.runner.links.link(self.runner.read())

    async def _send(self) -> None:
        self.link.reach(self.runner.read())
        async with self._sending:
            self.sent.append(self.link.connection.sid)
            self._sending.notify_all()
        self.on_send()

    def start(self) -> asyncio.Task[str]:
        return asyncio.create_task(exchange(self.link, self.request))

    async def sent_times(self, count: int) -> None:
        async with asyncio.timeout(2), self._sending:
            await self._sending.wait_for(lambda: len(self.sent) >= count)


async def test_a_reply_is_returned_and_confirmed():
    one = Exchange()
    one.on_send = lambda: one.reply.set_result("done")
    assert await one.start() == "done"
    await asyncio.sleep(0)
    assert len(one.sent) == 1
    assert one.runner.acknowledged == ["request"]


async def test_a_request_is_sent_again_after_a_reconnect():
    one = Exchange()
    waiting = one.start()
    await one.sent_times(1)
    one.runner.disconnect()
    await asyncio.sleep(0.05)
    assert len(one.sent) == 1
    one.runner.connect("process-2")
    await one.sent_times(2)
    assert one.sent[0] != one.sent[1]
    one.reply.set_result("done")
    assert await asyncio.wait_for(waiting, 1) == "done"


async def test_a_new_request_waits_for_the_runner():
    one = Exchange()
    one.runner.disconnect()
    one.link.observe(one.runner.read())
    waiting = one.start()
    await asyncio.sleep(0.05)
    assert one.sent == []
    one.on_send = lambda: one.reply.set_result("done")
    one.runner.connect()
    assert await asyncio.wait_for(waiting, 1) == "done"
    assert len(one.sent) == 1


async def test_a_connection_that_breaks_while_sending_is_tried_again():
    one = Exchange()
    # The row was read before: only sending finds out.
    one.runner.disconnect()
    waiting = one.start()
    await asyncio.sleep(0.05)
    assert one.sent == []
    one.runner.connect()
    await one.sent_times(1)
    one.reply.set_result("done")
    assert await asyncio.wait_for(waiting, 1) == "done"


@pytest.mark.parametrize("outage", [OperationalError, InterfaceError])
async def test_a_database_that_is_away_while_sending_says_nothing_about_a_request(
    outage,
):
    def fail() -> None:
        raise outage("server closed the connection unexpectedly")

    one = Exchange()
    one.on_send = fail
    waiting = one.start()
    await one.sent_times(3)
    one.on_send = lambda: one.reply.set_result("done")
    assert await asyncio.wait_for(waiting, 1) == "done"

    before_1_0 = Exchange(resumes=False)
    before_1_0.on_send = fail
    with pytest.raises(outage):
        await before_1_0.start()
    assert len(before_1_0.sent) == 1


async def test_missed_messages_repeat_the_request():
    one = Exchange()
    waiting = one.start()
    await one.sent_times(1)
    one.runner.links.interrupted()
    await one.sent_times(2)
    one.reply.set_result("done")
    assert await waiting == "done"


async def test_a_silent_loss_is_repeated_but_progress_is_not():
    one = Exchange(patience=0.05)
    waiting = one.start()
    for _ in range(6):
        await asyncio.sleep(0.02)
        one.received += 1
    assert len(one.sent) == 1
    await one.sent_times(3)
    one.reply.set_result("done")
    assert await waiting == "done"


async def test_a_reply_may_arrive_although_the_runner_is_away():
    one = Exchange()
    one.runner.disconnect()
    one.link.observe(one.runner.read())
    waiting = one.start()
    await asyncio.sleep(0)
    one.reply.set_result("done")
    assert await asyncio.wait_for(waiting, 1) == "done"
    assert one.sent == []


async def test_a_runner_that_stays_away_ends_the_request():
    one = Exchange()
    waiting = one.start()
    await one.sent_times(1)
    one.runner.disconnect(seconds_ago=301)
    with pytest.raises(RunnerOfflineError):
        await asyncio.wait_for(waiting, 1)
    assert one.runner.acknowledged == []


async def test_a_runner_before_1_0_gets_a_request_once():
    one = Exchange(resumes=False, patience=0.01)
    waiting = one.start()
    await one.sent_times(1)
    one.runner.connect()
    await asyncio.sleep(0.08)
    assert len(one.sent) == 1
    one.reply.set_result("done")
    assert await waiting == "done"
    await asyncio.sleep(0)
    assert one.runner.acknowledged == []


async def test_a_request_that_cannot_be_sent_fails_but_a_repetition_does_not():
    def fail() -> None:
        raise RuntimeError("workspace is stopping")

    one = Exchange()
    one.on_send = fail
    with pytest.raises(RuntimeError, match="stopping"):
        await one.start()

    two = Exchange()
    waiting = two.start()
    await two.sent_times(1)
    two.on_send = fail
    two.runner.connect()
    await two.sent_times(2)
    two.reply.set_result("done")
    assert await asyncio.wait_for(waiting, 1) == "done"


async def test_a_failure_is_the_reply_and_confirmed():
    one = Exchange()
    one.on_send = lambda: one.reply.set_exception(ValueError("bad chunk"))
    with pytest.raises(ValueError, match="bad chunk"):
        await one.start()
    await asyncio.sleep(0)
    assert one.runner.acknowledged == ["request"]


def test_an_interruption_is_explained():
    reply = {"code": "interrupted", "error": "x", "request_id": "r"}
    explained = explain_interruption(reply, "error")
    assert "Check the current state" in explained["error"]
    assert explained["request_id"] == "r"
    other = {"code": "not_found", "message": "gone"}
    assert explain_interruption(other, "message") == other
