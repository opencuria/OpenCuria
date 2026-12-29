"""Requests run once, and their replies are repeated until they are confirmed."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import socketio
import structlog.testing

from src.generated import realtime_runner as protocol
from src.interfaces.websocket import request_ledger, requests
from src.interfaces.websocket.interface import WebSocketInterface
from src.interfaces.websocket.request_ledger import Reply
from tests.support.harness import FakeHarnessService, harness_interface
from tests.support.waiting import eventually

WORKSPACE = str(uuid.UUID(int=61))
LISTING = {"workspace_id": WORKSPACE, "request_id": "r1", "path": "/workspace"}


class Rig:
    """The interface over a service whose listings the test controls."""

    def __init__(self) -> None:
        self.service = FakeHarnessService()
        self.listing = AsyncMock(return_value=[])
        self.service._list_files_impl = self.listing
        self.interface, self.emit = harness_interface(self.service)

    async def send(self, event: str, payload: object) -> None:
        await self.interface._sio.handlers["/"][event](payload)

    def results(self) -> list[dict[str, Any]]:
        return [
            call.args[1]
            for call in self.emit.await_args_list
            if call.args[0] == "files:list_result"
        ]


@pytest.fixture
def rig() -> Rig:
    return Rig()


async def test_copies_of_a_request_run_it_once(rig: Rig) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def slow(*_: object, **__: object) -> list[object]:
        started.set()
        await release.wait()
        return []

    rig.listing.side_effect = slow
    first = asyncio.create_task(rig.send("files:list", LISTING))
    await started.wait()
    # One copy waits, should the request end without a reply; others are dropped.
    copy = asyncio.create_task(rig.send("files:list", LISTING))
    await asyncio.sleep(0)
    await rig.send("files:list", LISTING)
    assert rig.results() == []
    release.set()
    await asyncio.gather(first, copy)
    await rig.send("files:list", LISTING)

    result, repeated = rig.results()
    assert result == repeated
    assert result["request_id"] == "r1"
    rig.listing.assert_awaited_once()

    await rig.send("request:ack", {"request_ids": ["r1"]})
    await rig.send("files:list", LISTING)
    assert len(rig.results()) == 2
    rig.listing.assert_awaited_once()


async def test_what_a_connection_lost_is_sent_over_the_next_one(rig: Rig) -> None:
    rig.emit.side_effect = socketio.exceptions.BadNamespaceError("/ is not connected")
    await rig.send("files:list", LISTING)
    await rig.send("files:list", {**LISTING, "request_id": "r2"})
    rig.emit.side_effect = None
    rig.emit.reset_mock()

    await rig.interface._send_kept_replies()
    assert [each["request_id"] for each in rig.results()] == ["r1", "r2"]
    await rig.send("request:ack", {"request_ids": ["r1", "r2"]})
    await rig.interface._send_kept_replies()
    assert len(rig.results()) == 2


async def test_a_failure_and_an_off_contract_request_are_answered_once(
    rig: Rig,
) -> None:
    rig.listing.side_effect = OSError("gone")
    for payload in (LISTING, {**LISTING, "request_id": "r2", "path": 7}):
        await rig.send("files:list", payload)
        await rig.send("files:list", payload)
    failed, repeated, refused, refused_again = rig.results()
    assert failed == repeated
    assert failed["error"] == "gone"
    assert refused == refused_again
    assert "path" in refused["error"]
    rig.listing.assert_awaited_once()


@pytest.mark.parametrize("request_id", [None, 7, "", "  ", "x" * 129])
async def test_requests_nobody_can_correlate_are_only_logged(
    rig: Rig, request_id: object
) -> None:
    with structlog.testing.capture_logs() as logs:
        await rig.send("files:list", {**LISTING, "request_id": request_id})
        await rig.send("files:list", ["not an object"])
    assert [each["event"] for each in logs] == ["request_without_id"] * 2
    assert rig.interface._requests.replies() == []
    rig.emit.assert_not_awaited()
    rig.listing.assert_not_awaited()


async def test_a_reply_longer_than_a_message_becomes_a_refusal(rig: Rig) -> None:
    entry = {"path": "/workspace/a", "type": "file", "size": 1}
    rig.listing.return_value = [
        {**entry, "name": "x" * protocol.SOCKETIO_MAX_FRAME_BYTES}
    ]
    await rig.send("files:list", LISTING)
    [result] = rig.results()
    assert result["entries"] == []
    assert "frame limit" in result["error"]


async def test_a_cancel_that_overtakes_its_request_stops_it(rig: Rig) -> None:
    await rig.send("harness:cancel", {"request_id": "r1"})
    await rig.send("files:list", LISTING)
    rig.listing.assert_not_awaited()
    rig.emit.assert_not_awaited()


async def _finish(interface: WebSocketInterface, request_id: str) -> AsyncMock:
    taken = AsyncMock()
    reply = Reply(
        protocol.FILES_LIST_RESULT,
        {
            "workspace_id": WORKSPACE,
            "request_id": request_id,
            "path": "/",
            "entries": [],
        },
        taken=taken,
    )

    async def run() -> Reply[Any]:
        return reply

    await interface._start_request(
        requests.Request("files:list", request_id, run, lambda _: reply)
    )
    return taken


async def test_a_guest_keeps_what_a_reply_rests_on_as_long_as_the_reply(
    rig: Rig,
) -> None:
    confirmed = await _finish(rig.interface, "r1")
    expired = await _finish(rig.interface, "r2")
    await rig.interface._expire_requests()
    confirmed.assert_not_awaited()
    await rig.send("request:ack", {"request_ids": ["r1"]})
    confirmed.assert_awaited_once_with()
    expired.assert_not_awaited()

    with patch.object(request_ledger, "KEPT_SECONDS", -1.0):
        await rig.interface._expire_requests()
    expired.assert_awaited_once_with()
    with patch.object(request_ledger, "KEPT_BYTES", 10):
        dropped = await _finish(rig.interface, "r3")
    dropped.assert_awaited_once_with()


async def test_a_guest_that_cannot_let_go_keeps_no_other_from_it(rig: Rig) -> None:
    lost = await _finish(rig.interface, "r1")
    lost.side_effect = ConnectionError("guest away")
    released = asyncio.Event()

    async def slowly() -> None:
        await asyncio.sleep(0.01)
        released.set()

    (await _finish(rig.interface, "r2")).side_effect = slowly
    with structlog.testing.capture_logs() as logs:
        await rig.send("request:ack", {"request_ids": ["r1", "r2"]})
    assert released.is_set(), "nobody waits for the other one"
    [failure] = logs
    assert failure["event"] == "reply_release_failed"
    assert failure["exc_info"] is lost.side_effect


async def test_a_runner_that_leaves_ends_its_requests_and_takes_no_new_ones(
    rig: Rig,
) -> None:
    release = asyncio.Event()

    async def slow(*_: object, **__: object) -> list[object]:
        await release.wait()
        return []

    rig.listing.side_effect = slow
    running = asyncio.create_task(rig.send("files:list", LISTING))
    await eventually(lambda: bool(rig.interface._requests.running()))
    rig.interface._leaving = True
    leaving = asyncio.create_task(rig.interface._drain_requests())
    await rig.send("files:list", {**LISTING, "request_id": "r2"})
    assert not leaving.done()
    release.set()
    await leaving
    await running
    assert [each["request_id"] for each in rig.results()] == ["r1"]
    rig.listing.assert_awaited_once()

    with patch.object(requests, "_DRAIN_TIMEOUT", 0.01):
        await rig.interface._drain_requests()
