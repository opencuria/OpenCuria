"""Tests for WorkspaceService generic stream sessions."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import asyncssh
import pytest

from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle
from src.runtime.guest_paths import guest_temp_path
from src.runtime.qemu.runtime import QemuRuntime
from src.services.sessions.streams.session import (
    STREAM_CHUNK_SIZE,
    StreamArgumentError,
    StreamEndedError,
)
from src.services.sessions.streams.tcp_relay import (
    TCP_RELAY_ARGV,
)
from tests.services.sessions.streams.stream_fixtures import (
    FakeStreamRuntime,
    stream_service,
)
from tests.support.local_runtime import run_guest_command_sync


class StreamValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_requires_argv_list(self) -> None:
        service, _rt, ws_id = stream_service()
        with pytest.raises(ValueError, match="command must be a non-empty argv list"):
            await service.streams.stream_start_process(ws_id, "c1", "echo hi")
        with pytest.raises(ValueError, match="command must be a non-empty argv list"):
            await service.streams.stream_start_process(ws_id, "c1", [])

    async def test_process_rejects_blocked_env(self) -> None:
        service, _rt, ws_id = stream_service()
        with pytest.raises(ValueError, match="env var 'LD_PRELOAD' is blocked"):
            await service.streams.stream_start_process(
                ws_id, "c1", ["env"], env={"LD_PRELOAD": "x"}
            )
        with pytest.raises(ValueError, match="env var 'PATH' is blocked"):
            await service.streams.stream_start_process(
                ws_id, "c1", ["env"], env={"PATH": "/x"}
            )

    async def test_an_environment_off_the_contract_starts_nothing(self) -> None:
        service, runtime, ws_id = stream_service()
        for env, problem in (
            (["A=1"], "Invalid stream env"),
            ({"A": 1}, "Invalid stream env entry"),
            ({"A" * 129: "x"}, "Invalid stream env entry"),
            ({"A": "x\0y"}, "Invalid stream env entry"),
            ({"1A": "x"}, "Invalid env var name"),
        ):
            with pytest.raises((ValueError, StreamArgumentError), match=problem):
                await service.streams.stream_start_process(
                    ws_id, "c1", ["env"], env=env
                )
        assert runtime.spawned == []

    async def test_a_command_off_the_contract_starts_nothing(self) -> None:
        service, runtime, ws_id = stream_service()
        for command, problem in (
            (["x"] * 65, "command has too many args"),
            (["echo", 1], "Invalid command argv entry"),
            (["echo", ""], "Invalid command argv entry"),
            (["echo", "a\0b"], "Invalid command argv entry"),
        ):
            with pytest.raises(ValueError, match=problem):
                await service.streams.stream_start_process(ws_id, "c1", command)
        assert runtime.spawned == []

    async def test_only_the_two_outputs_can_be_read(self) -> None:
        service, _runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "c1", ["cat"])
        with pytest.raises(ValueError, match="unknown stream: 'stdin'"):
            await service.streams.stream_output("c1", "stdin")

    async def test_reserved_session_not_usable_before_commit(self) -> None:
        service, _rt, _ws_id = stream_service()
        with pytest.raises(ValueError, match="Unknown stream"):
            await service.streams.stream_write("never-started", b"x")

    async def test_bad_connection_ids_rejected(self) -> None:
        service, _rt, ws_id = stream_service()
        for bad in ["", "a b", "a/b", "../x", "x" * 129, "a\nb"]:
            with pytest.raises(ValueError, match="Invalid connection_id"):
                await service.streams.stream_start_process(ws_id, bad, ["echo"])

    def test_tcp_relay_ignores_modules_in_its_working_directory(self) -> None:
        """A repository's socket.py or ssl.py cannot replace the relay's modules."""
        python = shutil.which("python3")
        assert python is not None
        with tempfile.TemporaryDirectory() as workspace:
            marker = Path(workspace) / "hijacked"
            for module in ("socket", "ssl", "select"):
                (Path(workspace) / f"{module}.py").write_text(
                    f"open({str(marker)!r}, 'a').write({module!r})\n"
                )
            argv = [python, *TCP_RELAY_ARGV[1:], "127.0.0.1", "1", "0", ""]
            isolated = run_guest_command_sync(argv, cwd=workspace, timeout=20)
            assert not marker.exists(), isolated.stderr
            assert "relay-error: connect failed" in isolated.stderr
            # Control: without -I the same layout would be imported.
            argv.remove("-I")
            run_guest_command_sync(argv, cwd=workspace, timeout=20)
            assert marker.exists()

    async def test_write_chunk_bound(self) -> None:
        service, _rt, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "w1", ["cat"])
        with pytest.raises(ValueError, match="stream write exceeds the chunk limit"):
            await service.streams.stream_write("w1", b"x" * (STREAM_CHUNK_SIZE + 1))
        await service.streams.stream_write("w1", b"hello")

    async def test_close_unknown_returns_closed_false(self) -> None:
        service, _rt, _ws = stream_service()
        result = await service.streams.stream_close("nope")
        assert result == {"connection_id": "nope", "closed": False}

    async def test_a_direct_connection_that_does_not_close_is_forgotten(self) -> None:
        """Its transport is gone; the guest does not keep anything of it."""
        service, runtime, ws_id = stream_service(FakeStreamRuntime(connections=True))
        await service.streams.stream_start_tcp(ws_id, "d1", "127.0.0.1", 80)
        runtime.process_close = AsyncMock(side_effect=OSError("transport gone"))
        result = await service.streams.stream_close("d1")
        assert result == {"connection_id": "d1", "closed": True}
        assert service.streams.find_stream("d1") is None

    async def test_close_workspace_streams_on_lifecycle(self) -> None:
        service, _runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "k1", ["sleep", "5"])
        await service.streams.stream_start_process(ws_id, "k2", ["sleep", "5"])
        closed = await service.streams.close_workspace_streams(ws_id, reason="stop")
        assert closed == 2
        assert service.streams._stream_count_for_workspace(ws_id) == 0

    async def test_a_stop_closes_streams_without_an_owner(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "a1", ["sleep", "5"])
        runtime.process_close = AsyncMock()
        await service.streams.detach_all()
        runtime.process_close.assert_awaited_once()
        assert service.streams._streams == {}

    async def test_slow_direct_connections_close_at_the_same_time(self) -> None:
        service, runtime, ws_id = stream_service(FakeStreamRuntime(connections=True))
        for conn_id in ("d1", "d2", "d3"):
            await service.streams.stream_start_tcp(ws_id, conn_id, "127.0.0.1", 80)
        await service.streams.stream_start_process(ws_id, "p1", ["sleep", "5"])
        connections = [s.handle for s in service.streams._streams.values() if s.direct]
        waiting: list[ProcessHandle] = []
        together = asyncio.Event()

        async def close(handle: ProcessHandle) -> None:
            if handle in connections:
                waiting.append(handle)
                if len(waiting) == len(connections):
                    together.set()
                await together.wait()
            if handle is connections[1]:
                raise OSError("transport gone")

        runtime.process_close = AsyncMock(side_effect=close)
        await asyncio.wait_for(service.streams.detach_all(), 5)
        assert runtime.process_close.await_count == 4
        assert service.streams._streams == {}

    async def test_workspace_mismatch_via_second_workspace(self) -> None:
        service, _rt, ws_id = stream_service()
        other = uuid.uuid4()
        service.registry._cache[other] = WorkspaceInfo(
            workspace_id=other,
            instance_id="instance-2",
            status="running",
        )
        await service.streams.stream_start_process(ws_id, "m1", ["sleep", "5"])
        session = service.streams._streams["m1"]
        assert session.workspace_id != other
        # stream_close pops by id regardless; workspace scoping is
        # enforced at the websocket layer (mismatch test lives there).


class RepeatedInputTests(unittest.IsolatedAsyncioTestCase):
    """The backend repeats a numbered piece until it knows that it arrived."""

    async def test_a_repeated_piece_is_written_once(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "c1", ["cat"])
        for sequence, piece in ((1, b"a"), (1, b"a"), (2, b"b"), (1, b"a")):
            await service.streams.stream_write("c1", piece, sequence)
        assert runtime.written == [b"a", b"b"]

    async def test_a_missing_piece_is_not_passed_over(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "c1", ["cat"])
        with pytest.raises(ValueError, match="stream input is out of order"):
            await service.streams.stream_write("c1", b"b", 2)
        await service.streams.stream_write("c1", b"a", 1)
        await service.streams.stream_write("c1", b"b", 2)
        assert runtime.written == [b"a", b"b"]

    async def test_a_repetition_joins_the_write_that_still_runs(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "c1", ["cat"])
        takes_input = asyncio.Event()

        async def write(
            handle: ProcessHandle, data: bytes, sequence: int | None = None
        ) -> None:
            await takes_input.wait()
            runtime.written.append(data)

        runtime.process_write = write
        first = asyncio.create_task(service.streams.stream_write("c1", b"a", 1))
        await asyncio.sleep(0)
        # The backend gave up waiting for the first one; its write goes on.
        first.cancel()
        again = asyncio.create_task(service.streams.stream_write("c1", b"a", 1))
        await asyncio.sleep(0)
        takes_input.set()
        await asyncio.wait_for(again, 5)
        assert runtime.written == [b"a"]

    async def test_input_that_failed_is_never_continued(self) -> None:
        service, runtime, ws_id = stream_service()
        await service.streams.stream_start_process(ws_id, "c1", ["cat"])
        attempts: list[bytes] = []

        async def write(
            handle: ProcessHandle, data: bytes, sequence: int | None = None
        ) -> None:
            attempts.append(data)
            raise RuntimeError("stream write failed: closed")

        runtime.process_write = write
        for _ in range(2):
            with pytest.raises(StreamEndedError, match="stream write failed"):
                await service.streams.stream_write("c1", b"a", 1)
        with pytest.raises(ValueError, match="stream input is out of order"):
            await service.streams.stream_write("c1", b"b", 2)
        assert attempts == [b"a"]


class QemuStreamKillTests(unittest.IsolatedAsyncioTestCase):
    async def test_qemu_kill_command_quotes_pidfile(self) -> None:
        runtime = object.__new__(QemuRuntime)
        pidfile = guest_temp_path("opencuria-stream-abc.pid")
        cmd = runtime._build_stream_kill_command(pidfile)
        assert pidfile in cmd
        assert "kill -TERM" in cmd
        assert "kill -KILL" in cmd

    async def test_qemu_close_does_eof_then_kill_then_close(self) -> None:
        runtime = object.__new__(QemuRuntime)
        fake_process = MagicMock(spec=asyncssh.SSHClientProcess)
        fake_process.stdin = MagicMock()
        fake_process.wait_closed = AsyncMock()
        fake_process.close = MagicMock()
        runtime._kill_stream_tree = AsyncMock()
        real = ProcessHandle(instance_id="inst-1", handle=fake_process)
        real.metadata["pidfile"] = guest_temp_path("pid-x")
        await runtime.process_close(real)
        fake_process.stdin.write_eof.assert_called()
        runtime._kill_stream_tree.assert_awaited_once_with(
            "inst-1", guest_temp_path("pid-x")
        )
        fake_process.close.assert_called()
        assert real.closed
