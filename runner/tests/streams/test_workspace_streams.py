"""Tests for WorkspaceService generic stream sessions."""

from __future__ import annotations

import unittest
import uuid
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.runtime.base import ProcessHandle
from src.service import WorkspaceService
from src.services.sessions.streams.session import STREAM_MAX_PER_WORKSPACE
from src.services.sessions.streams.tcp_relay import (
    validate_stream_host,
    validate_stream_port,
)


class FakeStreamRuntime:
    """Minimal runtime stub implementing only the stream surface."""

    def __init__(self) -> None:
        self.spawned: list[dict] = []
        self.closed: list[ProcessHandle] = []
        self.read_chunks: dict[str, list[bytes]] = {}
        self.fail_spawn = False

    async def spawn_process(self, instance_id, launch):
        if self.fail_spawn:
            raise FileNotFoundError("python3 missing")
        self.spawned.append(
            {
                "instance_id": instance_id,
                "command": list(launch.command),
                "workdir": launch.workdir,
                "env": dict(launch.env or {}),
            }
        )
        handle = ProcessHandle(instance_id=instance_id, handle=object())
        handle.metadata["reads"] = list(self.read_chunks.get("stdout", []))
        return handle

    async def process_read(self, handle, stream="stdout", size=65536):
        reads = handle.metadata.get("reads", [])
        if reads:
            return reads.pop(0)
        return b""

    async def process_write(self, handle, data: bytes) -> None:
        handle.metadata.setdefault("written", []).append(bytes(data))

    async def process_write_eof(self, handle) -> None:
        handle.metadata["eof"] = True

    async def process_wait(self, handle) -> int:
        return 0

    async def process_close(self, handle) -> None:
        handle.closed = True
        self.closed.append(handle)

    async def workspace_exists(self, instance_id: str) -> bool:
        return True


def _service(runtime=None):
    runtime = runtime or FakeStreamRuntime()
    service = WorkspaceService(runtime=runtime, settings=RunnerSettings())
    workspace_id = uuid.uuid4()
    service.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return service, runtime, workspace_id


class StreamValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_requires_argv_list(self) -> None:
        service, _rt, ws_id = _service()
        with pytest.raises(ValueError, match="command must be a non-empty argv list"):
            await service.streams.stream_start_process(ws_id, "c1", "echo hi")
        with pytest.raises(ValueError, match="command must be a non-empty argv list"):
            await service.streams.stream_start_process(ws_id, "c1", [])

    async def test_process_rejects_blocked_env(self) -> None:
        service, _rt, ws_id = _service()
        with pytest.raises(ValueError, match="env var 'LD_PRELOAD' is blocked"):
            await service.streams.stream_start_process(
                ws_id, "c1", ["env"], env={"LD_PRELOAD": "x"}
            )
        with pytest.raises(ValueError, match="env var 'PATH' is blocked"):
            await service.streams.stream_start_process(
                ws_id, "c1", ["env"], env={"PATH": "/x"}
            )

    async def test_process_does_not_source_credentials(self) -> None:
        service, runtime, ws_id = _service()
        await service.streams.stream_start_process(
            ws_id, "c1", ["my-mcp"], workdir="/workspace", env={"A": "b"}
        )
        spawned = runtime.spawned[0]
        assert spawned["env"] == {"A": "b"}
        assert ".opencuria-env.sh" not in " ".join(spawned["command"][:4])

    async def test_duplicate_connection_id_rejected(self) -> None:
        service, _rt, ws_id = _service()
        await service.streams.stream_start_process(ws_id, "dup", ["echo", "hi"])
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await service.streams.stream_start_process(ws_id, "dup", ["echo", "hi"])

    async def test_concurrent_duplicate_start_single_winner(self) -> None:
        """Concurrent starts with the same id: exactly one wins, no leak."""
        import asyncio

        service, runtime, ws_id = _service()
        started = asyncio.Event()
        release = asyncio.Event()
        orig_spawn = runtime.spawn_process

        async def _gated_spawn(instance_id, launch):
            started.set()
            await release.wait()
            return await orig_spawn(instance_id, launch)

        runtime.spawn_process = _gated_spawn
        first = asyncio.ensure_future(
            service.streams.stream_start_process(ws_id, "race", ["echo", "a"])
        )
        await started.wait()
        # Second start races while the first spawn is in flight: the slot
        # is already reserved, so it fails fast without spawning.
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await service.streams.stream_start_process(ws_id, "race", ["echo", "b"])
        release.set()
        won = await first
        assert won.connection_id == "race"
        assert len(runtime.spawned) == 1
        assert len(runtime.closed) == 0
        live = service.streams.get_stream("race")
        assert live.handle is not None

    async def test_failed_spawn_rolls_back_reservation(self) -> None:
        service, runtime, ws_id = _service()
        runtime.fail_spawn = True
        with pytest.raises(FileNotFoundError):
            await service.streams.stream_start_process(ws_id, "gone", ["x"])
        assert "gone" not in service.streams._streams
        # A retry after the failure can reuse the id.
        runtime.fail_spawn = False
        await service.streams.stream_start_process(ws_id, "gone", ["x"])
        assert service.streams.get_stream("gone") is not None

    async def test_reserved_session_not_usable_before_commit(self) -> None:
        service, _rt, _ws_id = _service()
        with pytest.raises(ValueError, match="Unknown stream"):
            service.streams.get_stream("never-started")

    async def test_per_workspace_limit(self) -> None:
        service, _rt, ws_id = _service()
        for i in range(STREAM_MAX_PER_WORKSPACE):
            await service.streams.stream_start_process(ws_id, f"c{i}", ["sleep", "1"])
        with pytest.raises(ValueError, match="too many streams for workspace"):
            await service.streams.stream_start_process(
                ws_id, "overflow", ["sleep", "1"]
            )

    async def test_bad_connection_ids_rejected(self) -> None:
        service, _rt, ws_id = _service()
        for bad in ["", "a b", "a/b", "../x", "x" * 129, "a\nb"]:
            with pytest.raises(ValueError, match="Invalid connection_id"):
                await service.streams.stream_start_process(ws_id, bad, ["echo"])

    async def test_tcp_host_port_validation(self) -> None:
        assert validate_stream_host("localhost") == "localhost"
        assert validate_stream_host("127.0.0.1") == "127.0.0.1"
        assert validate_stream_host("::1") == "::1"
        assert validate_stream_host("example.com") == "example.com"
        assert validate_stream_port(8080) == 8080
        for bad_host in ["", "a b", "x" * 256, "a\nb", "http://x"]:
            with pytest.raises(ValueError, match="Invalid stream host"):
                validate_stream_host(bad_host)
        for bad_port in [0, 70000, -1, True, "x"]:
            with pytest.raises(ValueError, match="Invalid stream port"):
                validate_stream_port(bad_port)

    async def test_tcp_tls_flag_and_sni(self) -> None:
        service, runtime, ws_id = _service()
        await service.streams.stream_start_tcp(
            ws_id, "t2", "example.com", 443, tls=True, server_hostname="sni.test"
        )
        cmd = runtime.spawned[0]["command"]
        assert cmd[5:] == ["--", "example.com", "443", "1", "sni.test"]

    def test_tcp_relay_ignores_modules_in_its_working_directory(self) -> None:
        """A repository's socket.py or ssl.py cannot replace the relay's modules."""
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path

        from src.services.sessions.streams.tcp_relay import TCP_RELAY_ARGV

        python = shutil.which("python3")
        assert python is not None
        with tempfile.TemporaryDirectory() as workspace:
            marker = Path(workspace) / "hijacked"
            for module in ("socket", "ssl", "select"):
                (Path(workspace) / f"{module}.py").write_text(
                    f"open({str(marker)!r}, 'a').write({module!r})\n"
                )
            argv = [python, *TCP_RELAY_ARGV[1:], "127.0.0.1", "1", "0", ""]
            isolated = subprocess.run(
                argv, cwd=workspace, capture_output=True, timeout=20, check=False
            )
            assert not marker.exists(), isolated.stderr
            assert b"relay-error: connect failed" in isolated.stderr
            # Control: without -I the same layout would be imported.
            argv.remove("-I")
            subprocess.run(
                argv, cwd=workspace, capture_output=True, timeout=20, check=False
            )
            assert marker.exists()

    async def test_tcp_python3_missing_clear_error(self) -> None:
        service, runtime, ws_id = _service()
        runtime.fail_spawn = True
        with pytest.raises(RuntimeError) as ctx:
            await service.streams.stream_start_tcp(ws_id, "t9", "localhost", 80)
        assert "python3" in str(ctx.value)

    async def test_write_chunk_bound(self) -> None:
        service, _rt, ws_id = _service()
        await service.streams.stream_start_process(ws_id, "w1", ["cat"])
        with pytest.raises(ValueError, match="stream write exceeds the chunk limit"):
            await service.streams.stream_write("w1", b"x" * (1024 * 1024 + 1))
        await service.streams.stream_write("w1", b"hello")

    async def test_close_unknown_returns_closed_false(self) -> None:
        service, _rt, _ws = _service()
        result = await service.streams.stream_close("nope")
        assert result == {"connection_id": "nope", "closed": False}

    async def test_close_workspace_streams_on_lifecycle(self) -> None:
        service, _runtime, ws_id = _service()
        await service.streams.stream_start_process(ws_id, "k1", ["sleep", "5"])
        await service.streams.stream_start_process(ws_id, "k2", ["sleep", "5"])
        closed = await service.streams.close_workspace_streams(ws_id, reason="stop")
        assert closed == 2
        assert service.streams._stream_count_for_workspace(ws_id) == 0

    async def test_close_all_streams(self) -> None:
        service, _runtime, ws_id = _service()
        await service.streams.stream_start_process(ws_id, "a1", ["sleep", "5"])
        closed = await service.streams.close_all_streams(reason="shutdown")
        assert closed == 1

    async def test_workspace_mismatch_via_second_workspace(self) -> None:
        service, _rt, ws_id = _service()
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


class QemuStreamKillTests(unittest.IsolatedAsyncioTestCase):
    async def test_qemu_kill_command_quotes_pidfile(self) -> None:
        from src.runtime.qemu.runtime import QemuRuntime

        runtime = object.__new__(QemuRuntime)
        cmd = runtime._build_stream_kill_command("/tmp/opencuria-stream-abc.pid")
        assert "/tmp/opencuria-stream-abc.pid" in cmd
        assert "kill -TERM" in cmd
        assert "kill -KILL" in cmd

    async def test_qemu_close_does_eof_then_kill_then_close(self) -> None:
        from unittest.mock import MagicMock

        import asyncssh

        from src.runtime.qemu.runtime import QemuRuntime

        runtime = object.__new__(QemuRuntime)
        fake_process = MagicMock(spec=asyncssh.SSHClientProcess)
        fake_process.stdin = MagicMock()
        fake_process.wait_closed = AsyncMock()
        fake_process.close = MagicMock()
        runtime._kill_stream_tree = AsyncMock()
        real = ProcessHandle(instance_id="inst-1", handle=fake_process)
        real.metadata["pidfile"] = "/tmp/pid-x"
        await runtime.process_close(real)
        fake_process.stdin.write_eof.assert_called()
        runtime._kill_stream_tree.assert_awaited_once_with("inst-1", "/tmp/pid-x")
        fake_process.close.assert_called()
        assert real.closed


class RelayFullDuplexTests(unittest.TestCase):
    def test_relay_uses_os_read_and_survives_stdin_eof(self) -> None:
        from src.services.sessions.streams.tcp_relay import TCP_RELAY_CODE

        # No BufferedReader.read after select (would block past select).
        assert "os.read(stdin_fd" in TCP_RELAY_CODE.replace("_os.read", "os.read")
        assert "fdin.read(" not in TCP_RELAY_CODE
        # stdin EOF half-closes but the loop keeps reading the server.
        assert "SHUT_WR" in TCP_RELAY_CODE
        # Find the stdin-EOF branch and assert no `break` right after
        # shutdown: the relay must keep draining the server reply.
        idx = TCP_RELAY_CODE.index("conn.shutdown(socket.SHUT_WR)")
        after = TCP_RELAY_CODE[idx : idx + 600]
        assert "break" not in after.split("conn_write_closed = True")[1][:200]

    def test_relay_request_halfclose_response(self) -> None:
        """Run the real relay against a local TCP server in a local process."""
        import os
        import socket
        import subprocess
        import sys
        import tempfile
        import threading

        from src.services.sessions.streams.tcp_relay import TCP_RELAY_CODE

        response = b"HTTP/1.0 200 OK\r\nContent-Length: 5\r\n\r\nhello"
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        received: list[bytes] = []

        def _serve() -> None:
            conn, _ = server.accept()
            with conn:
                data = b""
                conn.settimeout(10)
                while True:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                received.append(data)
                conn.sendall(response)
                conn.shutdown(socket.SHUT_WR)

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False, mode="w") as fh:
            fh.write(TCP_RELAY_CODE)
            relay_path = fh.name
        try:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    relay_path,
                    "--",
                    "127.0.0.1",
                    str(port),
                    "0",
                    "127.0.0.1",
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            assert proc.stdin is not None
            assert proc.stdout is not None
            proc.stdin.write(b"GET / HTTP/1.0\r\n\r\n")
            proc.stdin.flush()
            os.close(proc.stdin.fileno())  # half-close: relay sees EOF
            out = proc.stdout.read()
            err = proc.stderr.read() if proc.stderr is not None else b""
            proc.wait(timeout=20)
        finally:
            os.unlink(relay_path)
            server.close()
        assert proc.returncode == 0, f"relay stderr: {err!r}"
        assert out == response
        assert received[0] == b"GET / HTTP/1.0\r\n\r\n"


class StreamReservationRaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_during_spawn_rolls_back_without_closing_none(self) -> None:
        """A close racing an in-flight spawn never calls process_close(None)."""
        import asyncio

        service, runtime, ws_id = _service()
        started = asyncio.Event()
        release = asyncio.Event()
        orig_spawn = runtime.spawn_process
        seen_handles: list[object] = []
        orig_close = runtime.process_close

        async def _gated_spawn(instance_id, launch):
            started.set()
            await release.wait()
            return await orig_spawn(instance_id, launch)

        async def _tracking_close(handle) -> None:
            seen_handles.append(handle)
            assert handle is not None, "process_close must never see None"
            await orig_close(handle)

        runtime.spawn_process = _gated_spawn
        runtime.process_close = _tracking_close
        first = asyncio.ensure_future(
            service.streams.stream_start_process(ws_id, "racing", ["echo", "a"])
        )
        await started.wait()
        # Close while the spawn is still reserved (handle is None): the
        # reservation is dropped without touching the runtime.
        closed = await service.streams.stream_close("racing")
        assert closed["closed"]
        release.set()
        with pytest.raises(ValueError, match="Duplicate connection_id"):
            await first
        # The late spawn committed to a handle that nobody owns anymore:
        # it must have been closed exactly once (no leak), and never None.
        assert len(runtime.spawned) == 1
        assert len(runtime.closed) == 1
        assert all(h is not None for h in seen_handles)
        assert "racing" not in service.streams._streams
