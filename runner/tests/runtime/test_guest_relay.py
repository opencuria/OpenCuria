"""The relay: a session's standard streams connected with a broker's socket."""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from src.runtime import guest_relay
from src.runtime.managed_process import ProcessLaunch, relay_argv
from tests.support.guest import LocalGuest, close_process, is_running, start_process
from tests.support.waiting import wait_until


async def relay(control_path: str) -> asyncio.subprocess.Process:
    """Start the relay as the runner does."""
    return await asyncio.create_subprocess_exec(
        *relay_argv(control_path),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )


def frame(payload: bytes = b"", **header: object) -> bytes:
    raw = json.dumps(header).encode()
    return len(raw).to_bytes(4, "big") + len(payload).to_bytes(4, "big") + raw + payload


async def test_both_directions_pass_until_the_broker_hangs_up(
    guest: LocalGuest,
) -> None:
    control_path = str(guest.control())
    await start_process(ProcessLaunch(["cat"], control_path=control_path))
    data = bytes(range(256)) * 4096
    process = await relay(control_path)
    assert process.stdin is not None
    assert process.stdout is not None

    assert await process.stdout.readexactly(1) == guest_relay.CONNECTED
    process.stdin.write(frame(op="attach", stdout=0, stderr=0))
    process.stdin.write(frame(data, op="write", seq=1) + frame(op="eof", seq=2))
    received = b""
    while b'"op": "exit"' not in received:
        received += await asyncio.wait_for(process.stdout.read(65536), 10)
    process.stdin.write(frame(op="ack", exit=True))

    assert len(received) > len(data)
    assert await asyncio.wait_for(process.wait(), 10) == 0


async def test_the_relay_ends_with_its_session(guest: LocalGuest) -> None:
    control_path = str(guest.control())
    await start_process(ProcessLaunch(["cat"], control_path=control_path))
    process = await relay(control_path)
    assert process.stdin is not None
    assert process.stdout is not None
    assert await process.stdout.readexactly(1) == guest_relay.CONNECTED

    process.stdin.close()

    assert await asyncio.wait_for(process.wait(), 10) == 0
    # The process never notices.
    again = await relay(control_path)
    assert again.stdout is not None
    assert await again.stdout.readexactly(1) == guest_relay.CONNECTED
    assert await close_process(control_path) == 0
    assert await asyncio.wait_for(again.wait(), 10) == 0


@pytest.mark.parametrize("first", ["session", "broker"])
def test_the_relay_ends_with_either_side(guest: LocalGuest, first: str) -> None:
    control = guest.start(["cat"])
    (source, stdin), (stdout, target) = os.pipe(), os.pipe()
    pid = guest.relay(control, source, target)
    os.close(source)
    os.close(target)
    with open(stdout, "rb") as output, open(stdin, "wb", buffering=0) as session:
        assert output.read(1) == guest_relay.CONNECTED
        session.write(frame(op="hello", v=1))
        assert b'"hello"' in output.read1()

        if first == "broker":
            assert guest.close(control) == 0
        else:
            session.close()

        assert output.read() == b""
    assert wait_until(lambda: not is_running(pid))


async def test_a_socket_nobody_serves_is_reported(guest: LocalGuest) -> None:
    process = await relay(str(guest.control("missing")))
    stdout, _ = await asyncio.wait_for(process.communicate(), 10)

    assert process.returncode == guest_relay.NOBODY
    assert stdout == b""
    assert guest_relay.main([str(guest.root / "missing")]) == guest_relay.NOBODY
