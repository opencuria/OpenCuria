"""Streams across restarts of the runner, with real brokers and a lossy backend."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from src.interfaces.websocket import streams
from src.services.sessions.streams import adoption
from tests.support.guest import is_running
from tests.support.restarts import WORKSPACE, Runner
from tests.support.waiting import eventually

IDENTITY = {"workspace_id": str(WORKSPACE), "connection_id": "c1"}


async def _start_stream(runner: Runner, script: str) -> dict[str, Any]:
    epoch = runner.service.desktop.epoch
    await runner.service.desktop.desktop_action(
        WORKSPACE,
        "reserve",
        {
            "lease_id": "lease",
            "kind": "mcp",
            "owner_id": "owner",
            "revision": 1,
            "epoch": epoch,
        },
    )
    return await runner.ask(
        "workspace:stream_start",
        kind="process",
        command=["sh", "-c", script],
        workdir="/workspace",
        owner={"lease_id": "lease", "epoch": epoch},
    )


@pytest.fixture(autouse=True)
def messages_of_the_stream(runner: Runner) -> None:
    runner.identity = IDENTITY


@pytest.mark.parametrize("how", ["stop", "kill"])
async def test_output_and_result_survive_restarts_and_a_backend_that_is_away(
    runner: Runner, how: str
) -> None:
    lines = 60_000
    started = await _start_stream(
        runner,
        f"i=0; while [ $i -lt {lines} ]; do echo line $i; i=$((i+1)); done; exit 5",
    )
    assert (started["ok"], started.get("resumed")) == (True, None)
    await eventually(lambda: len(runner.backend.output) > 1000)

    await runner.restart(getattr(runner, how))
    assert (await runner.ask("workspace:stream_input", data=""))["ok"]
    runner.backend.away = True
    await asyncio.sleep(0.1)
    await runner.restart(getattr(runner, how))
    await asyncio.sleep(0.1)
    assert runner.backend.ends == []
    runner.backend.away = False

    await eventually(lambda: bool(runner.backend.ends), timeout=20)
    expected = b"".join(b"line %d\n" % index for index in range(lines))
    received = bytes(runner.backend.output)
    assert hashlib.sha256(received).digest() == hashlib.sha256(expected).digest()
    assert runner.backend.ends == [{**IDENTITY, "closed": True, "exit_code": 5}]
    await eventually(lambda: "stream:c1" not in runner.interface._running_tasks)
    await runner.restart(getattr(runner, how))
    gone = await runner.ask("workspace:stream_input", data="")
    assert (gone["ok"], gone["closed"]) == (False, True)


@pytest.mark.parametrize("how", ["stop", "kill"])
async def test_an_end_nobody_heard_of_is_told_by_the_next_process(
    runner: Runner, how: str
) -> None:
    runner.backend.answers = [{"ok": True}, *[{"ok": False}] * 1000]
    await _start_stream(runner, "echo done; exit 4")
    await eventually(lambda: len(runner.backend.ends) > 1)

    await runner.restart(getattr(runner, how))
    # The process is over, but its end is still to come.
    assert (await runner.ask("workspace:stream_input", data=""))["ok"]
    runner.backend.ends.clear()
    runner.backend.answers.clear()

    await eventually(lambda: bool(runner.backend.ends))
    assert runner.backend.ends[0] == {**IDENTITY, "closed": True, "exit_code": 4}
    assert runner.backend.output == b"done\n"


async def test_an_end_nobody_takes_is_told_only_so_long(runner: Runner) -> None:
    """The worker that waited for it was killed: nobody ever will."""
    runner.backend.answers = [{"ok": True}, *[{"ok": False}] * 1000]
    with patch.object(streams, "_UNOWNED_PATIENCE", 0.3):
        await _start_stream(runner, "echo done; exit 4")
        await eventually(lambda: bool(runner.backend.ends))
        await runner.disconnect()
        runner.backend.ends.clear()
        await asyncio.sleep(0.5)  # Away longer than that: it may still know somebody.
        assert "stream:c1" in runner.interface._running_tasks

        await runner.connect()
        await eventually(lambda: "stream:c1" not in runner.interface._running_tasks)
    assert runner.backend.ends

    runner.backend.ends.clear()
    await runner.restart(runner.stop)
    await asyncio.sleep(0.1)
    assert runner.backend.ends == []


async def test_an_end_that_cannot_be_recorded_is_told_all_the_same(
    runner: Runner,
) -> None:
    full = AsyncMock(side_effect=sqlite3.OperationalError("database or disk is full"))
    intents = runner.service.streams.intent_store
    with (
        patch.object(intents, "record_end", full),
        patch.object(intents, "set_state", full),
        patch.object(intents, "end_delivered", full),
    ):
        await _start_stream(runner, "echo done; exit 4")
        await eventually(lambda: bool(runner.backend.ends))

    [end] = runner.backend.ends
    assert (end["exit_code"], end["closed"]) == (4, False)
    assert runner.backend.output == b"done\n"


async def test_a_stream_closed_while_its_start_is_prepared_does_not_go_on(
    runner: Runner, tmp_path: Path
) -> None:
    probe = runner.runtime.probe_managed_token
    asked, answer = asyncio.Event(), asyncio.Event()

    async def slow_probe(instance_id: str) -> dict[str, str]:
        asked.set()
        await answer.wait()
        return await probe(instance_id)

    script = f"echo $$ > {tmp_path / 'pid'}; exec cat"
    with patch.object(runner.runtime, "probe_managed_token", slow_probe):
        starting = asyncio.create_task(_start_stream(runner, script))
        await asked.wait()
        closing = asyncio.create_task(runner.ask("workspace:stream_close"))
        await asyncio.sleep(0.05)
        answer.set()
        await starting

    assert (await closing)["closed"] is True
    assert runner.service.streams.find_stream("c1") is None
    pid = tmp_path / "pid"
    assert not (pid.exists() and is_running(int(pid.read_text())))


async def test_input_repeated_to_the_next_process_is_applied_once(
    runner: Runner, tmp_path: Path
) -> None:
    await _start_stream(runner, f"exec cat >> {tmp_path / 'input'}")
    pieces = [b"%d," % number for number in range(1, 21)]
    for number, piece in enumerate(pieces, 1):
        write = {"data": base64.b64encode(piece).decode(), "sequence": number}
        assert (await runner.ask("workspace:stream_input", **write))["ok"]
        if number % 5 == 0:
            await runner.restart(runner.kill if number % 2 else runner.stop)
            # Its answer was lost, so the backend repeats it.
            assert (await runner.ask("workspace:stream_input", **write))["ok"]
    eof = await runner.ask("workspace:stream_close", eof=True)
    assert (eof["ok"], eof["eof"], eof["closed"]) == (True, True, False)
    await runner.ask("workspace:stream_close", eof=True)

    await eventually(lambda: bool(runner.backend.ends))
    assert (tmp_path / "input").read_bytes() == b"".join(pieces)
    late = await runner.ask("workspace:stream_input", data="eA==", sequence=21)
    assert (late["ok"], late["closed"]) == (False, True)
    late = await runner.ask("workspace:stream_close", eof=True)
    assert (late["ok"], late["closed"]) == (False, True)


async def test_the_owner_of_a_stream_decides_how_long_it_waits(
    runner: Runner,
) -> None:
    await _start_stream(runner, "echo hello; exec cat")
    await eventually(lambda: len(runner.backend.output) > 0)
    runner.backend.away = True

    await runner.service.streams.close_owner_streams("lease")
    runner.backend.away = False

    await eventually(lambda: bool(runner.backend.ends))
    assert runner.backend.ends == [
        {**IDENTITY, "closed": True, "error": "The runner closed the stream"}
    ]


async def test_a_lost_process_ends_its_stream_with_an_error(runner: Runner) -> None:
    await _start_stream(runner, "exec cat")
    [client] = runner.runtime._brokers.values()
    await client.detach()

    await eventually(lambda: bool(runner.backend.ends))
    [end] = runner.backend.ends
    assert end["error"] == "The process ended without a result"
    assert "exit_code" not in end


async def test_an_unreachable_guest_keeps_its_streams(runner: Runner) -> None:
    await _start_stream(runner, "exec cat")
    connect = runner.runtime._connect_broker
    runner.runtime._connect_broker = AsyncMock(side_effect=ConnectionError("away"))
    with (
        patch.object(streams, "STREAM_SETTLE_TIMEOUT", 0.01),
        patch.object(adoption, "_FIRST_RETRY", 0.01),
    ):
        await runner.restart(runner.kill)
        assert (await runner.ask("workspace:stream_input", data=""))["ok"]
        runner.runtime._connect_broker = connect
        write = {"data": base64.b64encode(b"back").decode(), "sequence": 1}
        assert (await runner.ask("workspace:stream_input", **write))["ok"]
    await eventually(lambda: bytes(runner.backend.output) == b"back")


async def test_a_runner_that_leaves_answers_no_call_the_backend_repeats(
    runner: Runner,
) -> None:
    await _start_stream(runner, "exec cat")
    runner.interface._leaving = True
    asked = asyncio.create_task(runner.ask("workspace:stream_input", data=""))
    done, _ = await asyncio.wait({asked}, timeout=0.1)
    assert not done
    asked.cancel()
    await asyncio.gather(asked, return_exceptions=True)
