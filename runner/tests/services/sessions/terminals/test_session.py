"""One terminal in a guest that is this host, attached to again and again."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Iterator
from pathlib import Path
from typing import TypeVar
from unittest.mock import AsyncMock, patch

import pytest

from src.runtime.base import PtyLaunch
from src.runtime.guest_paths import guest_control_path
from src.runtime.managed_process import ProcessGoneError
from src.services.sessions.terminals import session as session_module
from src.services.sessions.terminals.session import TerminalGoneError, TerminalSession
from src.services.sessions.terminals.store import TerminalRecord
from tests.support.guest import kill, pid_of
from tests.support.streams import ManagedProcessRuntime
from tests.support.waiting import eventually

T = TypeVar("T")


@pytest.fixture(autouse=True)
def short_pauses() -> Iterator[None]:
    with patch.object(session_module, "_FIRST_RETRY", 0.01):
        yield


@pytest.fixture
def record(guest_control_root: Path) -> TerminalRecord:
    """Return the record of the terminal."""
    path = guest_control_path("t1")
    assert path.startswith(str(guest_control_root))
    return TerminalRecord("t1", uuid.UUID(int=1), "guest", path, None, 0, 0)


@pytest.fixture
async def runtime(
    record: TerminalRecord, tmp_path: Path
) -> AsyncIterator[ManagedProcessRuntime]:
    """Return the runtime of a guest whose terminal echoes what it reads."""
    runtime = ManagedProcessRuntime()
    launch = PtyLaunch(
        record.control_path,
        workdir=str(tmp_path),
        command=["sh", "-c", "stty -echo -onlcr; echo ready; exec cat"],
    )
    first = await runtime.exec_pty("guest", launch)
    await runtime.pty_detach(first)
    yield runtime
    await runtime.close_managed_process("guest", record.control_path)


async def soon(awaitable: Awaitable[T]) -> T:
    return await asyncio.wait_for(awaitable, 10)


async def read_until(session: TerminalSession, end: int) -> list[tuple[int, bytes]]:
    """Return the pieces of output up to the one that reaches *end*."""
    pieces: list[tuple[int, bytes]] = []
    while not pieces or pieces[-1][0] + len(pieces[-1][1]) < end:
        read = await soon(session.read())
        assert read is not None
        pieces.append((read[0].position, read[0].data))
    return pieces


async def test_output_goes_on_where_the_client_has_it(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    assert await session.attach(None) == 0
    await read_until(session, len(b"ready\n"))

    assert await session.attach(6) == 6
    await session.write(b"next\n")

    assert (await read_until(session, 11))[0][0] == 6
    await session.detach()


async def test_an_attachment_skips_nothing_that_was_not_read_yet(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    """One client's position does not make the output of the others end."""
    session = TerminalSession(record, runtime, 0, 0)
    await session.attach(None)
    await read_until(session, 6)
    await session.write(b"next\n")
    [client] = runtime._brokers.values()
    await eventually(lambda: client._outputs["stdout"].position == 11)

    assert await session.attach(11) == 6

    assert b"".join(data for _, data in await read_until(session, 11)) == b"next\n"
    await session.detach()


async def test_reading_again_repeats_all_output_even_if_a_client_attaches(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    await session.attach(None)
    first = await soon(session.read())
    assert first is not None
    assert first[1]

    session.read_again()
    await session.stop_attaching()
    assert await session.attach(6) == 0

    again = await soon(session.read())
    assert again is not None
    assert again == (first[0], False), "repeated output is no use of the terminal"
    await session.detach()


async def test_held_output_stays_in_the_guest_until_it_is_read_again(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    await session.attach(None)
    reading = asyncio.create_task(session.read())
    session.hold()
    # An attachment that was under way does not change that.
    await session.attach(None)
    await asyncio.sleep(0.1)
    assert not reading.done()

    session.read_again()

    output = await soon(reading)
    assert output is not None
    assert (output[0].position, output[1]) == (0, True)
    await session.detach()


async def test_an_unreachable_guest_is_asked_until_it_answers(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    attach = AsyncMock(side_effect=[ConnectionError, ConnectionError])
    with patch.object(runtime, "_connect_broker", attach):
        session.read_again()
        await eventually(lambda: attach.await_count == 2)

    # Input that comes in between waits for the terminal.
    await soon(session.write(b"early\n"))
    pieces = await read_until(session, len(b"ready\nearly\n"))

    assert b"".join(data for _, data in pieces) == b"ready\nearly\n"
    await session.detach()


async def test_input_fails_when_the_guest_stays_away(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    away = AsyncMock(side_effect=ConnectionError)
    with (
        patch.object(runtime, "_connect_broker", away),
        patch.object(session_module, "_INPUT_TIMEOUT", 0.05),
    ):
        session.read_again()
        with pytest.raises(asyncio.TimeoutError):
            await session.write(b"lost\n")
        await session.stop_attaching()


async def test_a_terminal_that_is_over_has_no_output_and_takes_no_input(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    await session.attach(None)
    await runtime.close_managed_process("guest", record.control_path)

    with pytest.raises(ProcessGoneError):
        await session.attach(None)

    assert await soon(session.read()) is None
    with pytest.raises(TerminalGoneError):
        await session.write(b"late\n")
    with pytest.raises(TerminalGoneError):
        await session.resize(80, 24)


async def test_the_exit_of_the_program_ends_the_output(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    await session.attach(None)
    await read_until(session, 6)
    kill(pid_of(Path(record.control_path)))
    assert await soon(session.read()) is None
    await session.detach()


async def test_input_keeps_its_order_across_attachments(
    runtime: ManagedProcessRuntime, record: TerminalRecord
) -> None:
    session = TerminalSession(record, runtime, 0, 0)
    await session.attach(None)
    lines = [b"%03d\n" % number for number in range(100)]

    async def write() -> None:
        for line in lines:
            await session.write(line)

    writing = asyncio.create_task(write())
    for _ in range(5):
        await session.attach(0)
        await asyncio.sleep(0.01)
    await soon(writing)

    shown: dict[int, int] = {}
    end = len(b"ready\n") + sum(map(len, lines))
    await session.attach(0)
    for position, data in await read_until(session, end):
        shown.update({position + index: byte for index, byte in enumerate(data)})
    assert bytes(shown[index] for index in range(end)) == b"ready\n" + b"".join(lines)
    await session.detach()
