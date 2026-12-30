"""Calls to the app-server and the requests it makes of its host."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any

import pytest

from apps.harness.engines.codex import protocol
from apps.harness.engines.codex.protocol import (
    CodexProtocol,
    CodexProtocolError,
    CodexRefusedRequestError,
)
from tests.apps.harness.engines.codex.codex_fixtures import QueueStream
from tests.support.rendered_logs import SECRET, rendered_logs


class RecordingStream:
    """A Codex stream that never receives and records what the host sends."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.closed = asyncio.Event()

    async def receive(self) -> bytes:
        await self.closed.wait()
        return b""

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def send_eof(self) -> None:
        self.closed.set()

    async def wait_closed(self) -> int:
        return 0

    async def aclose(self) -> None:
        self.closed.set()


async def _handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
    if method == "item/tool/call":
        raise CodexRefusedRequestError(f"Stale request for {SECRET}")
    raise RuntimeError(f"host failure quoting {SECRET}")


async def test_refusals_are_denied_silently_and_failures_without_text() -> None:
    stream = RecordingStream()
    rpc = CodexProtocol(stream, _handler)
    try:
        with rendered_logs() as logs:
            await rpc._handle(1, "item/tool/call", {})
            await rpc._handle(2, "account/chatgptAuthTokens/refresh", {})
    finally:
        await rpc.close()

    replies = [json.loads(line) for line in b"".join(stream.sent).splitlines()]
    assert [reply["id"] for reply in replies] == [1, 2]
    assert all("error" in reply and "result" not in reply for reply in replies)
    (failure,) = logs.events("codex_server_request_failed")
    assert failure["method"] == "account/chatgptAuthTokens/refresh"
    logs.assert_secret_safe("codex_server_request_failed")


@pytest.fixture
async def codex() -> AsyncGenerator[tuple[CodexProtocol, QueueStream]]:
    """A protocol whose other side the test plays."""
    stream = QueueStream()
    rpc = CodexProtocol(stream, _handler)
    try:
        yield rpc, stream
    finally:
        await rpc.close()


async def test_a_call_outlasts_a_runner_that_is_away(codex, monkeypatch, settings):
    """The app-server runs on meanwhile; its turn must not be given up."""
    rpc, stream = codex
    monkeypatch.setattr(protocol, "CALL_TIMEOUT", 0.05)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 5
    asked = asyncio.create_task(rpc.request("turn/steer", {}))
    await stream.output.get()
    await asyncio.sleep(0.2)
    await stream.input.put(b'{"id":1,"result":{"turnId":"t"}}\n')
    assert await asyncio.wait_for(asked, 5) == {"turnId": "t"}


async def test_a_call_that_is_never_answered_ends_the_protocol(
    codex, monkeypatch, settings
):
    rpc, _stream = codex
    monkeypatch.setattr(protocol, "CALL_TIMEOUT", 0.05)
    settings.RUNNER_RECONNECT_GRACE_SECONDS = 0
    with pytest.raises(TimeoutError):
        await rpc.request("turn/steer", {})
    with pytest.raises(CodexProtocolError, match="acceptance unknown"):
        await rpc.event()


async def test_an_interrupt_does_not_wait_for_a_runner(codex, monkeypatch):
    rpc, _stream = codex
    timeouts = {**CodexProtocol.REPLY_TIMEOUTS, "turn/interrupt": 0.05}
    monkeypatch.setattr(CodexProtocol, "REPLY_TIMEOUTS", timeouts)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(rpc.request("turn/interrupt", {}), 5)


async def test_a_question_without_an_answer_leaves_nothing_uncertain(
    codex, monkeypatch
):
    rpc, stream = codex
    monkeypatch.setattr(
        CodexProtocol, "REPLY_TIMEOUTS", {"account/rateLimits/read": 0.05}
    )
    with pytest.raises(TimeoutError):
        await rpc.request("account/rateLimits/read", {})
    # Its late answer is nobody's any more.
    await stream.input.put(b'{"id":1,"result":{}}\n{"id":2,"result":{"ok":1}}\n')
    assert await rpc.request("turn/steer", {}) == {"ok": 1}


async def test_a_protocol_that_is_given_up_ends_every_wait_with_the_first_reason(codex):
    rpc, stream = codex
    asked = asyncio.create_task(rpc.request("turn/steer", {}))
    await stream.output.get()
    rpc.fail(CodexProtocolError("first"))
    rpc.fail(CodexProtocolError("second"))
    for wait in (asked, rpc.event(), rpc.request("turn/steer", {})):
        with pytest.raises(CodexProtocolError, match="first"):
            await wait


async def test_notifications_are_counted_as_they_arrive(codex):
    rpc, stream = codex
    assert rpc.received == 0
    note = b'{"method":"turn/started","params":{}}\n'
    await stream.input.put(note + note)
    await rpc.event()
    assert rpc.received == 2, "the second one was not taken yet"


async def test_a_call_waits_for_what_codex_said_before_it():
    """The chat shows the text first; a token refresh waits for nothing."""
    seen: list[str] = []

    async def carry_out(method: str, _params: dict[str, Any]) -> dict[str, Any]:
        seen.append(method)
        return {}

    stream = QueueStream()
    rpc = CodexProtocol(stream, carry_out)
    try:
        await stream.input.put(
            b'{"method":"item/completed","params":{}}\n'
            b'{"id":1,"method":"item/tool/call","params":{}}\n'
            b'{"id":2,"method":"account/chatgptAuthTokens/refresh","params":{}}\n'
            b'{"method":"turn/completed","params":{}}\n'
        )
        assert (await rpc.event())["method"] == "item/completed"
        assert (await stream.output.get())["id"] == 2
        assert seen == ["account/chatgptAuthTokens/refresh"], "still being shown"
        assert (await rpc.event())["method"] == "turn/completed"
        assert (await stream.output.get())["id"] == 1
    finally:
        await rpc.close()


async def test_rpc_cancellation_fails_other_requests_and_drains_tasks():
    stream = QueueStream()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(method: str, params: dict[str, Any]) -> dict[str, Any]:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return {}

    rpc = CodexProtocol(stream, handler)
    await stream.input.put(
        b'{"id":"managed-task","method":"item/tool/call","params":{}}\n'
    )
    following = asyncio.create_task(rpc.event())
    await asyncio.wait_for(started.wait(), 1)
    first = asyncio.create_task(rpc.request("turn/start", {}))
    second = asyncio.create_task(rpc.request("account/read", {}))
    await stream.output.get()
    await stream.output.get()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(CodexProtocolError, match="acceptance unknown"):
        await second
    await asyncio.wait_for(cancelled.wait(), 1)
    with pytest.raises(CodexProtocolError, match="acceptance unknown"):
        await following
    await rpc.close()
    assert rpc.reader.done()
    assert not rpc.pending
    assert not rpc.handlers
