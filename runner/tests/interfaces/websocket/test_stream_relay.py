"""Output leaves in order, in few sends, and never fills the runner's memory."""

from __future__ import annotations

import asyncio

import pytest

from src.interfaces.websocket import stream_relay
from src.interfaces.websocket.stream_relay import OutputRelay, StreamName
from src.runtime.managed_process import ProcessOutput
from tests.support.waiting import eventually


class _Guest:
    """The two outputs of a process, and who takes them."""

    def __init__(self, stdout: list[bytes], stderr: list[bytes] | None = None) -> None:
        self.outputs = {"stdout": list(stdout), "stderr": list(stderr or [])}
        self.positions = {"stdout": 0, "stderr": 0}
        self.sent: list[tuple[StreamName, int, bytes]] = []
        self.may_send = asyncio.Event()
        self.may_send.set()
        self.relay = OutputRelay(self._read, self._send)

    async def _read(self, stream: StreamName) -> ProcessOutput:
        await asyncio.sleep(0)
        waiting = self.outputs[stream]
        data = waiting.pop(0) if waiting else b""
        output = ProcessOutput(self.positions[stream], data)
        self.positions[stream] += len(data)
        return output

    async def _send(self, stream: StreamName, output: ProcessOutput) -> None:
        await self.may_send.wait()
        self.sent.append((stream, output.position, output.data))

    def received(self, stream: StreamName) -> bytes:
        """Return a stream's output; every send has to go on where one ended."""
        received = b""
        for name, position, data in self.sent:
            if name == stream:
                assert position == len(received)
                received += data
        return received


async def test_what_piles_up_behind_a_send_leaves_as_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream_relay, "STREAM_OUTPUT_CHUNK", 10)
    guest = _Guest([bytes([65 + n]) for n in range(26)], [b"error"])
    guest.may_send.clear()
    relaying = asyncio.create_task(guest.relay.run())
    await eventually(lambda: guest.outputs == {"stdout": [], "stderr": []})
    guest.may_send.set()
    await asyncio.wait_for(relaying, 5)

    assert guest.received("stdout") == b"ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    assert guest.received("stderr") == b"error"
    assert max(len(data) for _, _, data in guest.sent) <= 10
    assert len(guest.sent) < 8


async def test_a_slow_backend_stops_the_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(stream_relay, "STREAM_SENDER_BYTES", 2000)
    guest = _Guest([b"x" * 500] * 100)
    guest.may_send.clear()
    relaying = asyncio.create_task(guest.relay.run())
    for _turn in range(100):
        await asyncio.sleep(0)
    # What is read is held here: the rest stays in the guest.
    assert guest.positions["stdout"] < 3500
    guest.may_send.set()
    await asyncio.wait_for(relaying, 5)
    assert len(guest.received("stdout")) == 50_000


async def test_what_was_read_before_a_failure_still_arrives() -> None:
    guest = _Guest([b"before"])
    read = guest._read

    async def fail_after(stream: StreamName) -> ProcessOutput:
        output = await read(stream)
        if stream == "stdout" and not output.data:
            raise ConnectionError("the guest is gone")
        if stream == "stderr":
            await asyncio.Event().wait()
        return output

    with pytest.raises(ConnectionError, match="the guest is gone"):
        await asyncio.wait_for(OutputRelay(fail_after, guest._send).run(), 5)
    assert guest.received("stdout") == b"before"


async def test_a_failed_send_ends_the_relay_without_leaving_tasks() -> None:
    guest = _Guest([b"x"] * 1000)

    async def refuse(_stream: StreamName, _output: ProcessOutput) -> None:
        raise ValueError("too large")

    before = asyncio.all_tasks()
    with pytest.raises(ValueError, match="too large"):
        await asyncio.wait_for(OutputRelay(guest._read, refuse).run(), 5)
    assert asyncio.all_tasks() == before
