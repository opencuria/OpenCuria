"""Tests for open streams whose runner disconnects, returns or restarts."""

from __future__ import annotations

import asyncio
from typing import Literal

import pytest

from apps.harness.access import stream_guard
from apps.harness.access.stream_calls import StreamCalls
from apps.harness.access.stream_guard import StreamGuard
from apps.harness.access.stream_state import StreamState
from tests.apps.harness.support.resuming_runner import (
    INPUT,
    ResumingRunner,
    RunnerStream,
    fast_reconnects,
    refused,
)


@pytest.fixture(autouse=True)
def fast(monkeypatch, settings):
    fast_reconnects(monkeypatch)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 300


class Guarded:
    """Streams under guard and the reasons they ended with."""

    def __init__(self, *, resumes: bool = True) -> None:
        self.runner = ResumingRunner(resumes=resumes)
        self.streams: dict[str, StreamState] = {}
        self.failures: dict[str, str] = {}
        self.guard = StreamGuard(
            StreamCalls(
                emit=self.runner.emit,
                call=self.runner.call,
                link=self.runner.link,
                resolve_timeout=lambda given: given or 1.0,
            ),
            "ws-1",
            self.streams,
            fail=self._fail,
        )

    def _fail(self, state: StreamState, error: str) -> None:
        self.failures[state.connection_id] = error
        state.finish(error=error)
        self.guard.update()

    def open(
        self, connection_id: str, kind: Literal["process", "tcp"] = "process"
    ) -> StreamState:
        state = self.streams[connection_id] = StreamState(connection_id, kind=kind)
        state.runner = self.runner.link.connection
        self.runner.streams[connection_id] = RunnerStream({})
        self.guard.update()
        return state

    async def ended(self, state: StreamState) -> str:
        await asyncio.wait_for(state.close_event.wait(), 2)
        return self.failures[state.connection_id]


async def test_a_reconnect_ends_nothing():
    one = Guarded()
    streams = [one.open("process"), one.open("tcp", "tcp")]
    one.runner.disconnect()
    await asyncio.sleep(0.06)
    one.runner.connect()
    await asyncio.sleep(0.06)
    assert [state.closed for state in streams] == [False, False]
    assert one.runner.calls == []


async def test_a_runner_that_stays_away_ends_all_streams():
    one = Guarded()
    streams = [one.open("process"), one.open("tcp", "tcp")]
    one.runner.disconnect(seconds_ago=299.9)
    for state in streams:
        assert await one.ended(state) == "the runner is offline"


async def test_a_deleted_runner_ends_its_streams():
    one = Guarded()
    state = one.open("process")
    one.runner.deleted = True
    assert await one.ended(state) == "the runner is offline"


async def test_a_database_that_is_away_ends_nothing():
    one = Guarded()
    state = one.open("process")
    one.runner.outage = ConnectionError("no database")
    one.runner.disconnect()
    await asyncio.sleep(0.05)
    assert not state.closed


async def test_a_restarted_runner_is_asked_for_its_streams():
    one = Guarded()
    kept, dropped = one.open("kept"), one.open("dropped")
    del one.runner.streams["dropped"]
    one.runner.restart(keep=True)
    assert await one.ended(dropped) == "the runner was restarted and lost the stream"
    await asyncio.sleep(0.02)
    assert not kept.closed
    # The question takes no input number and carries nothing.
    asked = [payload for event, payload in one.runner.calls if event == INPUT]
    assert {payload["data"] for payload in asked} == {""}
    assert not any("sequence" in payload for payload in asked)
    # It is asked once for every restart.
    assert len(asked) == 2
    one.runner.restart(keep=True)
    await one.runner.called(INPUT, 3)
    assert not kept.closed


async def test_a_restarted_runner_that_says_nothing_ends_the_stream(monkeypatch):
    monkeypatch.setattr(stream_guard, "PROBE_BUDGET", 0.05)
    one = Guarded()
    state = one.open("process")
    one.runner.faults = [refused] * 1000
    one.runner.restart(keep=True)
    assert "did not say whether it kept the stream" in await one.ended(state)


async def test_a_restart_ends_tcp_streams():
    """Their other end was the runner process itself."""
    one = Guarded()
    state = one.open("tcp", "tcp")
    one.runner.restart(keep=False)
    assert await one.ended(state) == "the runner was restarted"
    assert one.runner.calls == []


async def test_streams_of_older_runners_end_with_the_session():
    one = Guarded(resumes=False)
    first = one.open("first")
    one.runner.connect()
    assert await one.ended(first) == "the runner connection was lost"
    one.runner.link.observe(one.runner.read())
    second = one.open("second")
    one.runner.disconnect()
    assert await one.ended(second) == "the runner is offline"


async def test_an_update_of_the_runner_ends_the_streams_of_the_older_one():
    one = Guarded(resumes=False)
    state = one.open("process")
    one.runner.row.capabilities = ResumingRunner().row.capabilities
    one.runner.connect("process-2")
    assert await one.ended(state) == "the runner connection was lost"


async def test_nothing_is_followed_without_open_streams():
    one = Guarded()
    state = one.open("process")
    await asyncio.sleep(0.05)
    assert one.runner.reads > 0
    state.finish()
    one.guard.update()
    await asyncio.sleep(0.05)
    before = one.runner.reads
    await asyncio.sleep(0.08)
    assert one.runner.reads == before
    # The next stream is followed again.
    again = one.open("again")
    one.runner.disconnect(seconds_ago=400)
    assert await one.ended(again) == "the runner is offline"


async def test_a_stream_that_is_not_started_yet_is_left_to_its_start():
    one = Guarded()
    one.open("open")
    starting = one.streams["starting"] = StreamState("starting")
    one.runner.disconnect(seconds_ago=400)
    await one.ended(one.streams["open"])
    assert not starting.closed
