"""The runner's client of a broker: lost connections, slow readers, bad answers."""

from __future__ import annotations

import asyncio
import functools
import hashlib
import itertools
import json
import sys
import tracemalloc
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from src.runtime import broker_client
from src.runtime.broker_client import WRITE_SIZE, BrokerClient, BrokerConnection
from src.runtime.managed_process import (
    OutputPositions,
    ProcessGoneError,
    ProcessOutput,
    ProcessState,
    TerminalSize,
)
from tests.support.guest import (
    LocalConnection,
    LocalGuest,
    attach_client,
    connect_broker,
    is_running,
    kill,
    pid_of,
)
from tests.support.waiting import eventually

SLEEP = ["sleep", "60"]


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Connect again at once: what is tested is that it happens."""
    monkeypatch.setattr(broker_client, "_FIRST_RETRY", 0.01)


def frame(payload: bytes = b"", **header: object) -> bytes:
    raw = json.dumps(header).encode()
    return len(raw).to_bytes(4, "big") + len(payload).to_bytes(4, "big") + raw + payload


ATTACHED = frame(op="attached", stdout=0, stderr=0, seq=0, exit=None)


async def read_all(client: BrokerClient, stream: str = "stdout") -> bytes:
    """Read a stream to its end and confirm it; its positions must fit."""
    output = b""
    while True:
        piece = await asyncio.wait_for(client.output(stream, 65536), 15)
        assert piece.position == len(output)
        if not piece.data:
            return output
        output += piece.data
        client.acknowledge(stream, len(output))


# --- Lost connections -----------------------------------------------------------------


class Unreliable:
    """A connection that breaks after some bytes, in the middle of anything."""

    def __init__(self, connection: BrokerConnection, sent: int, received: int) -> None:
        self._connection = connection
        self._sent = sent
        self._received = received

    def write(self, data: bytes) -> None:
        self._connection.write(data[: max(0, self._sent)])
        self._sent -= len(data)
        if self._sent < 0:
            raise ConnectionResetError

    async def read(self) -> bytes:
        if self._received <= 0:
            raise ConnectionResetError
        data = (await self._connection.read())[: self._received]
        self._received -= len(data)
        return data

    def close(self) -> None:
        self._connection.close()


def unreliable(control: str, seed: int) -> Callable[[], Awaitable[BrokerConnection]]:
    """Return how to connect with a broker over connections that break soon."""
    made = itertools.count()

    async def connect() -> BrokerConnection:
        connection = await connect_broker(control)
        faults = hashlib.sha256(f"{seed}:{next(made)}".encode()).digest()
        # Long enough for the handshake, so that every connection gets on.
        sent, received = (300 * 2 ** (byte % 11) + byte for byte in faults[:2])
        return Unreliable(connection, sent, received)

    return connect


@pytest.mark.parametrize("seed", range(4))
async def test_both_directions_survive_connections_that_break_anywhere(
    guest: LocalGuest, seed: int
) -> None:
    program = (
        "import sys\n"
        "while data := sys.stdin.buffer.read1(10000):\n"
        "    sys.stdout.buffer.write(data)\n"
        "    sys.stderr.buffer.write(data[:100])\n"
        "    sys.stdout.buffer.flush()\n"
    )
    control = str(guest.start([sys.executable, "-c", program]))
    client = BrokerClient(unreliable(control, seed))
    await client.attach()
    pieces = [bytes([number]) * (number * 997 % 9000 + 1) for number in range(40)]

    async def write() -> None:
        for piece in pieces:
            await client.write(piece)
        await client.write_eof()

    writing = asyncio.create_task(write())
    output, errors = await asyncio.gather(read_all(client), read_all(client, "stderr"))
    await writing

    digests = [hashlib.sha256(each).hexdigest() for each in (output, b"".join(pieces))]
    assert digests[0] == digests[1]
    assert errors
    assert client.state == ProcessState("ended", 0, len(output), len(errors))
    await client.release()


async def test_a_new_client_goes_on_where_the_last_one_confirmed(
    guest: LocalGuest,
) -> None:
    control = str(guest.start(["sh", "-c", "printf 0123456789; cat"]))
    first = await attach_client(control)
    assert await first.output("stdout", 4) == ProcessOutput(0, b"0123")
    first.acknowledge("stdout", 4)
    await first.write(b"abc")
    await eventually(lambda: first._outputs["stdout"].reported == 4)
    await first.detach()

    # Without a position it continues at the oldest byte nobody confirmed.
    second = await attach_client(control)
    assert second.position("stdout") == 4
    assert second.accepted == 1
    third = await attach_client(control, OutputPositions(stdout=8))
    assert third.position("stdout") == 8
    assert (await third.output("stdout", 100)).position == 8
    await third.detach()
    await second.detach()


async def test_an_attached_process_that_nobody_hears_of_is_asked_for_again(
    guest: LocalGuest,
) -> None:
    """What waits for an answer when a connection is lost gets it on the next."""
    control = str(guest.start(["cat"]))
    connections: list[LocalConnection] = []
    reachable = asyncio.Event()
    reachable.set()

    async def connect() -> BrokerConnection:
        await reachable.wait()
        connections.append(await connect_broker(control))
        return connections[-1]

    client = BrokerClient(connect)
    await client.attach()
    reachable.clear()
    connections[-1].close()
    await eventually(lambda: not client._attached)
    asked = asyncio.create_task(client.status())
    written = asyncio.create_task(client.write(b"x"))
    client.resize(1, 1)
    client.acknowledge("stdout", 0)
    await asyncio.sleep(0)
    reachable.set()

    status = await asyncio.wait_for(asked, 10)
    await asyncio.wait_for(written, 10)
    # What was written at the same time may have come back before the status.
    assert status.stdout in ((0, 0), (0, 1))
    assert status.exit_code is None
    assert (await client.output("stdout", 1)).data == b"x"
    await client.terminate()
    with pytest.raises(ProcessGoneError):
        await client.status()


async def test_a_broker_that_is_gone_for_good_ends_the_following(
    guest: LocalGuest,
) -> None:
    control = guest.start(SLEEP)
    client = await attach_client(str(control))
    writing = asyncio.create_task(client.write(b"x" * WRITE_SIZE, sequence=5))
    asking = [asyncio.create_task(client.status()) for _ in range(2)]
    await asyncio.gather(*asking)

    kill(pid_of(control))

    assert await asyncio.wait_for(client.wait(), 10) is None
    assert client.state == ProcessState("lost")
    with pytest.raises(ProcessGoneError, match="lost"):
        await writing
    with pytest.raises(ProcessGoneError, match="lost"):
        await client.terminate()
    assert await client.output("stdout", 1) == ProcessOutput(0, b"")


async def test_a_question_that_nobody_can_answer_any_more_fails(
    guest: LocalGuest, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = await attach_client(str(guest.start(SLEEP)))
    monkeypatch.setattr(client, "_send", lambda frame: None)
    asked = asyncio.create_task(client.status())
    await asyncio.sleep(0)

    await client.detach()

    with pytest.raises(ProcessGoneError, match="detached"):
        await asked


async def test_an_unexpected_failure_never_leaves_anybody_waiting(
    guest: LocalGuest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It says nothing about the process, which goes on in the guest."""
    client = await attach_client(str(guest.start(["cat"])))
    connect, attempts = client._connect, itertools.count()

    async def fail_first() -> BrokerConnection:
        if next(attempts) < 3:
            raise RuntimeError("nobody expected this")
        return await connect()

    monkeypatch.setattr(client, "_connect", fail_first)
    assert client._connection is not None
    client._connection.close()

    await asyncio.wait_for(client.write(b"x"), 10)
    assert (await client.output("stdout", 1)).data == b"x"
    assert client.state is None
    await client.terminate()


# --- Slow sides -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["stream", "terminal"])
async def test_a_reader_that_pauses_bounds_what_waits_here(
    guest: LocalGuest, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setattr(broker_client, "_UNREAD_LIMIT", 1024 * 1024)
    program = "import sys; sys.stdout.write('0123456789abcde\\n' * 512 * 1024)"
    control = str(guest.start([sys.executable, "-c", program], kind=kind))
    client = await attach_client(control, terminal=kind == "terminal")
    limit = 1024 * 1024 if kind == "stream" else 256 * 1024

    await eventually(lambda: client._outputs["stdout"].unread >= limit)
    await asyncio.sleep(0.2)
    assert client._outputs["stdout"].unread < limit + 256 * 1024

    size = 0
    while piece := (await asyncio.wait_for(client.output("stdout", 65536), 10)).data:
        size += len(piece)
        client.acknowledge("stdout", size)
        await asyncio.sleep(0)
    ending = 2 if kind == "terminal" else 1
    assert size == (15 + ending) * 512 * 1024
    assert client.state == ProcessState("ended", 0, size, 0)


async def test_output_is_confirmed_soon_but_not_byte_by_byte(
    guest: LocalGuest,
) -> None:
    control = str(guest.start(["sh", "-c", "printf 0123456789; sleep 60"]))
    client = await attach_client(control)
    sent: list[bytes] = []
    send = client._send
    client._send = lambda frame: (sent.append(frame), send(frame))[1]

    for position in range(1, 11):
        assert (await client.output("stdout", 1)).data
        client.acknowledge("stdout", position)
    assert sent == []

    await eventually(lambda: bool(sent))
    assert [json.loads(each[8:]) for each in sent] == [
        {"op": "ack", "stdout": 10, "stderr": 0}
    ]
    assert (await client.status()).stdout == (10, 10)


async def test_input_waits_for_a_process_that_reads_late(
    guest: LocalGuest, tmp_path: Path
) -> None:
    gate = tmp_path / "gate"
    program = f"until [ -e {gate} ]; do sleep 0.02; done; exec sha256sum"
    client = await attach_client(str(guest.start(["sh", "-c", program])))
    data = b"y" * WRITE_SIZE

    # The guest holds 4 MiB for the process, and as much may wait here.
    await asyncio.wait_for(asyncio.gather(*[client.write(data) for _ in range(4)]), 10)
    waiting = [asyncio.create_task(client.write(data)) for _ in range(4)]
    done, _ = await asyncio.wait(waiting, timeout=0.3)
    assert not done
    with pytest.raises(BufferError, match="does not read"):
        await client.write(b"one more")
    assert (await client.status()).queued > 3 * WRITE_SIZE

    # A caller that stops waiting does not take its input back.
    waiting.pop().cancel()
    eof = asyncio.create_task(client.write_eof())
    gate.touch()
    await asyncio.wait_for(asyncio.gather(eof, *waiting), 10)
    digest = hashlib.sha256(data * 8).hexdigest()
    assert (await read_all(client)).decode() == f"{digest}  -\n"


async def test_numbered_input_is_applied_once_whoever_repeats_it(
    guest: LocalGuest,
) -> None:
    client = await attach_client(str(guest.start(["cat"])))
    # They may come in any order, and more than once at a time.
    late = asyncio.create_task(client.write(b"two", 2))
    again = asyncio.create_task(client.write(b"two", 2))
    await asyncio.sleep(0.05)
    assert not late.done()
    await client.write(b"one", 1)
    await asyncio.gather(late, again)
    await client.write(b"never", 1)
    await client.write_eof(3)
    await client.write_eof(3)

    assert await read_all(client) == b"onetwo"
    assert client.accepted == 3
    with pytest.raises(ProcessGoneError, match="ended"):
        await client.write(b"late")
    with pytest.raises(ValueError, match="too long"):
        await client.write(b"x" * (WRITE_SIZE + 1))
    with pytest.raises(ValueError, match="unknown stream"):
        await client.output("stdin", 1)


# --- The end --------------------------------------------------------------------------


async def test_only_one_client_follows_a_process(guest: LocalGuest) -> None:
    control = guest.start(["cat"])
    first = await attach_client(str(control))
    second = await attach_client(str(control))

    assert await asyncio.wait_for(first.wait(), 10) is None
    assert first.state == ProcessState("replaced")
    await second.write(b"x")
    assert (await second.output("stdout", 1)).data == b"x"

    # Whoever lost it may still end it with the guest's command, not by itself.
    with pytest.raises(ProcessGoneError, match="replaced"):
        await first.terminate()
    assert is_running(pid_of(control))


@pytest.mark.parametrize("forget", [False, True])
async def test_a_result_is_there_until_it_is_released(
    guest: LocalGuest, *, forget: bool
) -> None:
    control = guest.start(["sh", "-c", "echo out; exit 7"])
    for _ in range(2):
        client = await attach_client(str(control))
        assert (await client.output("stdout", 100)).data == b"out\n"
        assert await client.wait() == 7
        await client.detach()

    client = await attach_client(str(control))
    assert await client.wait() == 7
    await client.release(forget=forget)

    state = guest.state(control)
    assert state == (
        ProcessState("absent") if forget else ProcessState("ended", 7, 4, 0)
    )


async def test_an_end_is_carried_through_over_lost_connections(
    guest: LocalGuest,
) -> None:
    control = guest.start(["sh", "-c", "trap '' TERM; while :; do sleep 0.1; done"])
    pid = pid_of(control)
    connections: list[LocalConnection] = []

    async def connect() -> BrokerConnection:
        connections.append(await connect_broker(str(control)))
        return connections[-1]

    client = BrokerClient(connect)
    await client.attach()
    ending = asyncio.create_task(client.terminate(forget=True))
    await asyncio.sleep(0.05)
    connections[-1].close()

    await asyncio.wait_for(ending, 10)

    # The broker itself ends right after it told so.
    await eventually(lambda: not is_running(pid))
    assert guest.state(control) == ProcessState("absent")


async def test_a_terminal_is_resized(guest: LocalGuest) -> None:
    script = "trap 'stty size' WINCH; echo ready; while :; do sleep 0.01; done"
    control = guest.start(
        ["sh", "-c", script], kind="terminal", size=TerminalSize(80, 24)
    )
    client = await attach_client(str(control), terminal=True)

    async def text(ending: bytes) -> bytes:
        output = b""
        while not output.endswith(ending):
            output += (await asyncio.wait_for(client.output("stdout", 99), 10)).data
        return output

    await text(b"ready\r\n")
    client.resize(132, 50)

    assert await text(b"\r\n") == b"50 132\r\n"


# --- Answers no broker of this version gives ------------------------------------------


class Scripted:
    """A connection with prepared answers; afterwards it stays silent or ends."""

    def __init__(self, *answers: bytes, silent: bool = False) -> None:
        self._answers = list(answers)
        self._silent = silent
        self.sent = b""
        self.closed = asyncio.Event()

    def write(self, data: bytes) -> None:
        self.sent += data

    async def read(self) -> bytes:
        if self._answers:
            return self._answers.pop(0)
        if self._silent:
            await self.closed.wait()
        return b""

    def close(self) -> None:
        self.closed.set()


async def scripted(connections: list[Scripted]) -> BrokerConnection:
    if not connections:
        raise ProcessGoneError(ProcessState("gone"))
    return connections.pop(0)


@pytest.mark.parametrize(
    "answer",
    [
        b"",
        (65537).to_bytes(4, "big") + bytes(4),
        (2).to_bytes(4, "big") + (1024 * 1024 + 1).to_bytes(4, "big") + b"{}",
        (5).to_bytes(4, "big") + bytes(4) + b"{json",
        (2).to_bytes(4, "big") + bytes(4) + b"[]",
        (60_000).to_bytes(4, "big") + bytes(4) + b"[" * 60_000,
        frame(op="attached", stdout=0, stderr=0),
        frame(op="attached", stdout="0", stderr=0, seq=0),
        frame(op="attached", stdout=-1, stderr=0, seq=0),
        frame(op="attached", stdout=0, stderr=0, seq=2**63),
        frame(b"x", op="output", stream="stdin", position=0),
    ],
)
async def test_a_broker_that_makes_no_sense_is_a_failed_connection(
    answer: bytes,
) -> None:
    client = BrokerClient(functools.partial(scripted, [Scripted(answer)]))

    with pytest.raises(OSError, match="broker"):
        await client.attach()

    assert client.state is None


async def test_a_broker_that_does_not_answer_is_given_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(broker_client, "_ATTACH_TIMEOUT", 0.05)
    connection = Scripted(silent=True)

    with pytest.raises(ConnectionError, match="did not answer"):
        await BrokerClient(functools.partial(scripted, [connection])).attach()

    assert connection.closed.is_set()


async def test_what_newer_brokers_add_is_ignored() -> None:
    answers = [
        frame(op="hello", v=1, news=True),
        frame(op="greeting", text="hi") + ATTACHED,
        frame(op="error", code="detached") + frame(op="error", code="operation"),
        frame(b"abc", op="output", stream="stdout", position=0, color="red"),
        # Repeated bytes count once, whatever they are.
        frame(b"abcdef", op="output", stream="stdout", position=0),
        frame(op="exit", code=0, reason="done"),
    ]
    client = BrokerClient(functools.partial(scripted, [Scripted(*answers)]))
    await client.attach()

    assert await client.wait() == 0
    assert await client.output("stdout", 100) == ProcessOutput(0, b"abcdef")
    assert client.state == ProcessState("ended", 0, 6, 0)
    await client.release()


class Flood(Scripted):
    """A guest that sends output for as long as somebody takes it."""

    def __init__(self, size: int, gap: int = 0) -> None:
        super().__init__(ATTACHED)
        self._size = size
        self._gap = gap
        self.position = 0
        self.frames = 0

    async def read(self) -> bytes:
        await asyncio.sleep(0)
        if self._answers:
            return await super().read()
        self.frames += 1
        self.position += self._size + self._gap
        start = self.position - self._size - self._gap
        return frame(b"x" * self._size, op="output", stream="stdout", position=start)


@pytest.mark.parametrize(("size", "gap"), [(1, 0), (1, 1), (65536, 0)])
async def test_what_waits_for_a_reader_takes_no_more_memory_than_that(
    monkeypatch: pytest.MonkeyPatch, size: int, gap: int
) -> None:
    """However small a hostile guest cuts its output, or skips some of it."""
    monkeypatch.setattr(broker_client, "_UNREAD_LIMIT", 64 * 1024)
    connection = Flood(size, gap)
    client = BrokerClient(functools.partial(scripted, [connection]))
    tracemalloc.start()
    await client.attach()
    before = tracemalloc.get_traced_memory()[0]

    await eventually(lambda: client._is_full() or connection.frames > 2000, timeout=20)
    used = tracemalloc.get_traced_memory()[0] - before
    tracemalloc.stop()

    assert used < 180 * 1024
    positions = [(await client.output("stdout", size)).position for _ in range(2)]
    assert positions == [0, size + gap]
    await client.detach()


async def test_the_output_of_a_process_that_has_to_end_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody may read it any more, and the end comes only after all of it."""
    monkeypatch.setattr(broker_client, "_UNREAD_LIMIT", 256 * 1024)
    connection = Flood(65536)
    client = BrokerClient(functools.partial(scripted, [connection]))
    await client.attach()
    await eventually(client._is_full)
    received = connection.frames

    ending = asyncio.create_task(client.terminate())
    await eventually(lambda: connection.frames > received + 500)
    assert client._outputs["stdout"].unread < 256 * 1024 + 65536 + 4096

    connection._answers += [frame(op="terminated"), b""]
    await asyncio.wait_for(ending, 10)
    await client.detach()


async def test_input_that_was_refused_is_sent_again_once_there_is_room() -> None:
    connection = Scripted(
        ATTACHED,
        frame(op="error", code="full", seq=1),
        frame(op="written", seq=0, queued=0, closed=False),
        frame(op="written", seq=1, queued=0, closed=False),
        silent=True,
    )
    client = BrokerClient(functools.partial(scripted, [connection]))
    await client.attach()

    await asyncio.wait_for(client.write(b"data"), 10)

    assert connection.sent.count(b'"op": "write"') == 2
    await client.detach()


async def test_an_exit_without_a_code_has_an_unknown_result() -> None:
    connection = Scripted(ATTACHED, frame(op="exit", code=None))
    client = BrokerClient(functools.partial(scripted, [connection]))
    await client.attach()

    assert await asyncio.wait_for(client.wait(), 10) is None
    assert client.state == ProcessState("ended", None, 0, 0)
