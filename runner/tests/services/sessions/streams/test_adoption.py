"""What a new runner process takes over from the streams of the last one."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path
from unittest import mock

import pytest

from src.models import WorkspaceInfo
from src.runtime import guest_paths
from src.runtime.managed_process import ProcessGoneError, ProcessState
from src.services.sessions.streams import adoption, session
from src.services.sessions.streams.admission import StreamOwner
from src.services.sessions.streams.manager import StreamManager
from src.services.sessions.streams.session import (
    StreamEnd,
    StreamEndedError,
    StreamPendingError,
    StreamSession,
)
from src.services.workspace_targets import WorkspaceTargets
from tests.services.sessions.streams.stream_fixtures import OwnerLeaseStore
from tests.support.guest import is_running, pid_of
from tests.support.streams import (
    ManagedProcessRuntime,
    control_path,
    intents,
    session_client,
    stream_row,
)
from tests.support.waiting import eventually

WORKSPACE = uuid.UUID(int=1)
OWNER: StreamOwner = {"lease_id": "lease", "epoch": "epoch"}
#: Appends its input to a file and says what it got.
APPEND = ["sh", "-c", 'exec tee -a "$0"']


class Runner:
    """The streams of one runner process after the other, in the same guest."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.runtime = ManagedProcessRuntime()
        self.leases = OwnerLeaseStore("mcp")
        self.streams = self._process()

    def _process(self) -> StreamManager:
        info = WorkspaceInfo(WORKSPACE, "guest", "running")
        return StreamManager(
            WorkspaceTargets(lambda _: info, lambda _: self.runtime),
            runtime=self.runtime,
            state_dir=self.state_dir,
            lease_store=self.leases,
            epoch="epoch",
        )

    async def start(self, command: list[str]) -> StreamSession:
        return await self.streams.stream_start_process(
            WORKSPACE, "c1", command, owner=OWNER
        )

    async def kill(self) -> None:
        """End the process without a word to the guest, and start the next one."""
        for client in list(self.runtime._brokers.values()):
            await client.detach()
        self.runtime._brokers.clear()
        self.streams = self._process()

    async def restart(self) -> adoption.AdoptedStreams:
        await self.kill()
        return await self.streams.adopt_streams()

    async def adopted(self) -> StreamSession:
        """Return the one stream the next process goes on with."""
        [stream] = (await self.restart()).sessions
        await asyncio.wait_for(stream.spawn_settled.wait(), 10)
        return stream

    async def read(self, size: int, *, confirm: bool = True) -> bytes:
        """Read *size* bytes of output, or up to its end."""
        data = b""
        while len(data) < size:
            piece = await asyncio.wait_for(
                self.streams.stream_output("c1", "stdout", size - len(data)), 10
            )
            if not piece.data:
                break
            data += piece.data
            if confirm:
                self.streams.stream_ack(
                    "c1", "stdout", piece.position + len(piece.data)
                )
        return data


@pytest.fixture
async def runner(tmp_path: Path):
    runner = Runner(tmp_path / "state")
    yield runner
    runner.runtime.fail_close = False
    for row in await intents(runner.streams).list_unfinished():
        await runner.streams.stream_close(row["connection_id"])
    await eventually(lambda: not runner.streams._settling)


async def test_a_stream_goes_on_with_what_nobody_confirmed(
    runner: Runner, tmp_path: Path
) -> None:
    await runner.start([*APPEND, str(tmp_path / "input")])
    await runner.streams.stream_write("c1", b"first", 1)
    assert await runner.read(5) == b"first"
    session = runner.streams.find_stream("c1")
    assert session is not None
    client = session_client(session)
    await eventually(lambda: client._outputs["stdout"].reported == 5)
    assert (await client.status()).stdout == (5, 5)
    await runner.streams.stream_write("c1", b"second", 2)
    assert await runner.read(6, confirm=False) == b"second"

    stream = await runner.adopted()

    assert (stream.workspace_id, stream.owner) == (WORKSPACE, OWNER)
    again = await runner.streams.stream_output("c1")
    assert (again.position, again.data) == (5, b"second")
    # The last process may have written this one, or not: the number tells.
    await runner.streams.stream_write("c1", b"second", 2)
    await runner.streams.stream_write("c1", b"third", 3)
    assert await runner.read(5) == b"third"
    await runner.streams.stream_write_eof("c1")
    await runner.streams.stream_write_eof("c1")
    assert await runner.read(1) == b""
    assert await runner.streams.stream_wait("c1") == 0
    assert (tmp_path / "input").read_bytes() == b"firstsecondthird"


async def test_a_process_that_ended_meanwhile_hands_over_its_result(
    runner: Runner,
) -> None:
    await runner.start(["sh", "-c", "read line; echo $line; exit 7"])
    await runner.streams.stream_write("c1", b"go\n", 1)
    await asyncio.sleep(0.3)

    await runner.adopted()

    assert await runner.read(100) == b"go\n"
    assert await runner.streams.stream_wait("c1") == 7


async def test_a_start_that_never_reached_the_guest_can_be_repeated(
    runner: Runner, tmp_path: Path
) -> None:
    async def never(*_: object) -> None:
        await asyncio.Event().wait()

    with mock.patch.object(runner.runtime, "_launch", side_effect=never) as launch:
        first = asyncio.create_task(runner.start(["true"]))
        await eventually(lambda: launch.call_count > 0)
        runner.streams._detached = True
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)

    [stream] = (await runner.restart()).sessions
    await asyncio.wait_for(stream.spawn_settled.wait(), 10)

    assert stream.lost is None
    assert await runner.streams.stream_resume(WORKSPACE, "c1", OWNER) is None
    await runner.start([*APPEND, str(tmp_path / "input")])
    resumed = await runner.streams.stream_resume(WORKSPACE, "c1", OWNER)
    assert resumed is runner.streams.find_stream("c1")
    # Also when the guest did start it before the last process ended.
    await runner.kill()
    await runner.start([*APPEND, str(tmp_path / "input")])
    await runner.streams.stream_write("c1", b"once", 1)
    assert await runner.read(4) == b"once"


async def test_a_confirmed_stream_that_never_started_is_reported(
    runner: Runner,
) -> None:
    binding = adoption.StreamBinding(WORKSPACE, "guest", "c1", OWNER)
    token = await runner.runtime.probe_managed_token("guest")
    await intents(runner.streams).reserve(binding.intent(), token)
    with mock.patch.object(adoption, "_FIRST_RETRY", 0.01):
        connect = runner.runtime._connect_broker
        reachable = asyncio.Event()

        async def dial(instance_id: str, control_path: str):
            if not reachable.is_set():
                raise ConnectionError("no route")
            raise ProcessGoneError(ProcessState("absent"))

        runner.runtime._connect_broker = dial
        [stream] = (await runner.restart()).sessions
        stream.confirmed = True
        reachable.set()
        await asyncio.wait_for(stream.spawn_settled.wait(), 10)
        runner.runtime._connect_broker = connect

    assert stream.lost == "The process was never started"
    assert runner.streams.find_stream("c1") is stream


async def test_a_stream_of_an_earlier_boot_is_over_and_not_started_again(
    runner: Runner,
) -> None:
    """The guest forgot everything of it, but it ran."""
    await runner.start(["cat"])
    path = await control_path(runner.streams, "c1")
    await runner.runtime.close_managed_process("guest", str(path))
    shutil.rmtree(path)
    token = await runner.runtime.probe_managed_token("guest")
    later = mock.AsyncMock(return_value={**token, "boot_id": "later"})

    with mock.patch.object(runner.runtime, "probe_managed_token", later):
        stream = await runner.adopted()

    assert stream.lost == "The process is not available: gone"
    assert await runner.streams.stream_resume(WORKSPACE, "c1", OWNER) is stream


async def test_a_process_nobody_can_attach_to_is_lost(runner: Runner) -> None:
    await runner.start(["cat"])
    path = (await stream_row(runner.streams, "c1"))["control_path"]
    await runner.runtime.close_managed_process("guest", path)

    stream = await runner.adopted()

    assert stream.handle is None
    assert stream.lost == "The process is not available: ended"


async def test_an_unreachable_guest_is_asked_while_the_owner_lives(
    runner: Runner,
) -> None:
    await runner.start(["cat"])
    connect = runner.runtime._connect_broker
    asked = 0

    async def dial(instance_id: str, control_path: str):
        nonlocal asked
        asked += 1
        raise ConnectionError("no route")

    runner.runtime._connect_broker = dial
    with (
        mock.patch.object(adoption, "_FIRST_RETRY", 0.01),
        mock.patch.object(session, "STREAM_SETTLE_TIMEOUT", 0.05),
    ):
        [stream] = (await runner.restart()).sessions
        await eventually(lambda: asked > 2)
        with pytest.raises(StreamPendingError):
            await runner.streams.stream_write("c1", b"x", 1)
        runner.runtime._connect_broker = connect
        await asyncio.wait_for(stream.spawn_settled.wait(), 10)
        await runner.streams.stream_write("c1", b"x", 1)
        assert await runner.read(1) == b"x"

        runner.runtime._connect_broker = dial
        [stream] = (await runner.restart()).sessions
        runner.leases.lease["expires_at"] = 0
        await asyncio.wait_for(stream.spawn_settled.wait(), 10)
    assert stream.lost == "The owner of the stream has ended"


async def test_an_adoption_ends_with_the_close_of_its_stream(runner: Runner) -> None:
    await runner.start(["cat"])
    with mock.patch.object(
        runner.runtime, "attach_process", side_effect=ConnectionError("no route")
    ):
        [stream] = (await runner.restart()).sessions
        await asyncio.sleep(0)
        assert await runner.streams.stream_close("c1") == {
            "connection_id": "c1",
            "closed": True,
        }
    assert stream.adoption is not None
    assert stream.adoption.cancelled()
    assert (await runner.restart()) == ([], [])


@pytest.mark.parametrize("ended", ["lease", "epoch", "unknown"])
async def test_streams_without_a_living_owner_are_closed(
    runner: Runner, ended: str
) -> None:
    """Of an owner nobody knows (its file was damaged) no lease does it."""
    await runner.start(["cat"])
    pid = pid_of(await control_path(runner.streams, "c1"), "child")
    await runner.kill()
    if ended == "lease":
        runner.leases.lease["state"] = "closing"
    elif ended == "epoch":
        runner.streams.epoch = "of-another-installation"
    else:
        runner.streams.lease_store = mock.AsyncMock(
            get=mock.AsyncMock(return_value=None)
        )

    assert await runner.streams.adopt_streams() == ([], [])

    await eventually(lambda: not runner.streams._settling)
    assert (await stream_row(runner.streams, "c1"))["state"] == "closed"
    assert not is_running(pid)


async def test_a_stream_is_found_where_an_earlier_version_put_it(
    runner: Runner, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await runner.start(["cat"])
    monkeypatch.setattr(guest_paths, "GUEST_CONTROL_ROOT", str(tmp_path / "later"))

    await runner.adopted()

    await runner.streams.stream_write("c1", b"still here", 1)
    assert await runner.read(10) == b"still here"


async def test_an_end_is_told_until_it_is_known(runner: Runner) -> None:
    stream = await runner.start(["sh", "-c", "exit 3"])
    assert await runner.read(1) == b""
    end = StreamEnd("c1", WORKSPACE, await runner.streams.stream_wait("c1"))
    await runner.streams.record_end(stream, end)

    # Killed before the close, and after it.
    assert await runner.restart() == ([], [end])
    await runner.streams.stream_close("c1")
    assert await runner.restart() == ([], [end])
    resumed = await runner.streams.stream_resume(WORKSPACE, "c1", OWNER)
    assert resumed is not None
    assert resumed.closed

    await runner.streams.end_delivered("c1")
    assert await runner.restart() == ([], [])


async def test_an_interrupted_close_is_finished(runner: Runner) -> None:
    await runner.start(["cat"])
    runner.runtime.fail_close = True
    with mock.patch.object(session, "STREAM_SETTLE_TIMEOUT", 0.05):
        assert not (await runner.streams.stream_close("c1"))["closed"]
    runner.runtime.fail_close = False

    assert await runner.restart() == ([], [])

    await eventually(lambda: not runner.streams._settling)
    assert (await stream_row(runner.streams, "c1"))["state"] == "closed"
    with pytest.raises(StreamEndedError, match="Stream was closed"):
        await runner.streams.stream_resume(WORKSPACE, "c1", OWNER)


async def test_a_stop_leaves_managed_streams_running(runner: Runner) -> None:
    await runner.start(["cat"])

    await runner.streams.detach_all()

    stream = await runner.adopted()
    assert stream.lost is None
    await runner.streams.stream_write("c1", b"alive", 1)
    assert await runner.read(5) == b"alive"


async def test_input_for_a_process_that_ended_is_refused_for_good(
    runner: Runner,
) -> None:
    await runner.start(["sh", "-c", "exec 0<&-; exit 3"])
    assert await asyncio.wait_for(runner.streams.stream_wait("c1"), 10) == 3
    with pytest.raises(StreamEndedError, match="stream write failed"):
        await runner.streams.stream_write("c1", b"late", 1)


async def test_a_stop_during_an_adoption_does_not_call_the_stream_ended(
    runner: Runner,
) -> None:
    await runner.start(["cat"])
    with mock.patch.object(
        runner.runtime, "attach_process", side_effect=ConnectionError("no route")
    ):
        await runner.restart()
        writing = asyncio.create_task(runner.streams.stream_write("c1", b"x", 1))
        await asyncio.sleep(0)
        await runner.streams.detach_all()
        with pytest.raises(StreamPendingError, match="stopping"):
            await asyncio.wait_for(writing, 10)

    assert (await runner.adopted()).lost is None


async def test_a_stop_during_a_start_does_not_end_the_process(runner: Runner) -> None:
    runner.runtime.gate = asyncio.Event()
    starting = asyncio.create_task(runner.start(["cat"]))
    await eventually(lambda: runner.streams.find_stream("c1") is not None)
    await runner.streams.detach_all()
    starting.cancel()
    await asyncio.gather(starting, return_exceptions=True)
    assert not runner.streams._settling
    runner.runtime.gate.set()
    runner.runtime.gate = None
    path = (await stream_row(runner.streams, "c1"))["control_path"]
    for _ in range(100):
        if (await runner.runtime.process_state("guest", path)).status == "running":
            break
        await asyncio.sleep(0.05)

    assert (await runner.adopted()).lost is None


async def test_the_streams_of_a_runner_without_stores_need_no_adoption() -> None:
    info = WorkspaceInfo(WORKSPACE, "guest", "running")
    streams = StreamManager(
        WorkspaceTargets(lambda _: info, lambda _: ManagedProcessRuntime())
    )
    assert await streams.adopt_streams() == ([], [])
    assert await streams.stream_resume(WORKSPACE, "c1", None) is None
