"""Real, localhost-only SSH integration tests for QEMU connection ownership.

These tests exercise AsyncSSH's actual transport and channel lifecycle without
starting a VM or requiring libvirt services. The production connector is
redirected to an ephemeral loopback server; all client SSH credentials and
host keys are generated in pytest's temporary directory.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import asyncssh
import pytest
from asyncssh.constants import EXTENDED_DATA_STDERR, OPEN_RESOURCE_SHORTAGE
from typing_extensions import override

from src.runtime.base import CommandOutputLimitError, ProcessHandle
from src.runtime.managed_process import ProcessLaunch
from src.runtime.qemu import guest_exec as qemu_guest_exec
from src.runtime.qemu import ssh as qemu_ssh
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.ssh_guest import mark_of
from tests.support.waiting import eventually

# Preserve the real connector before the fixture patches only the runtime's
# connect call to route it to the ephemeral server.
_REAL_ASYNCSSH_CONNECT = asyncssh.connect


class _ServerControl:
    """Mutable state shared by the local SSH server and its test sessions."""

    def __init__(self) -> None:
        self.max_sessions: int | None = None
        # While set and not released, session requests wait here (counted).
        self.session_gate: asyncio.Event | None = None
        self.held_sessions = 0
        self.active_sessions = 0
        self.closed_sessions = 0
        self.refused_sessions = 0
        self.commands: list[str] = []
        self.stream_releases = {
            "stream-alpha": asyncio.Event(),
            "stream-beta": asyncio.Event(),
        }
        self.tar_floods = False
        # Commands reading stdin wait for this before they take the first byte.
        self.stdin_wanted = asyncio.Event()
        self.stdin_bytes = 0
        self.changed = asyncio.Event()
        self.tasks: set[asyncio.Task[Any]] = set()
        self.task_errors: list[BaseException] = []
        self.connections: set[Any] = set()
        self.client_connections: list[Any] = []
        self.connection_count = 0
        self.server_port = 0
        self.port = 0
        self.acceptors: list[Any] = []
        self.relays: list[_TCPRelay] = []

    def notify(self) -> None:
        self.changed.set()

    async def wait_for(self, predicate, *, timeout: float = 5.0) -> None:
        async def wait() -> None:
            while not predicate():
                self.changed.clear()
                # No other coroutine can run between the predicate check and
                # clear; every relevant state change sets this event.
                if not predicate():
                    await self.changed.wait()

        await asyncio.wait_for(wait(), timeout=timeout)

    def start_task(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)

        def completed(done: asyncio.Task[Any]) -> None:
            self.tasks.discard(done)
            if not done.cancelled():
                error = done.exception()
                if error is not None:
                    self.task_errors.append(error)

        task.add_done_callback(completed)


class _TCPRelay:
    """Tiny local TCP relay which can blackhole both directions on demand."""

    def __init__(self, destination_port: int) -> None:
        self.destination_port = destination_port
        self.blackhole = False
        self.server: asyncio.AbstractServer | None = None
        self.handlers: set[asyncio.Task[Any]] = set()
        self.writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> int:
        self.server = await asyncio.start_server(self._client_connected, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    def _client_connected(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.create_task(self._handle(reader, writer))
        self.handlers.add(task)
        task.add_done_callback(self.handlers.discard)

    async def _handle(
        self, client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
    ) -> None:
        backend_writer: asyncio.StreamWriter | None = None
        self.writers.add(client_writer)
        try:
            backend_reader, backend_writer = await asyncio.open_connection(
                "127.0.0.1", self.destination_port
            )
            self.writers.add(backend_writer)

            async def forward(
                source: asyncio.StreamReader, destination: asyncio.StreamWriter
            ) -> None:
                while data := await source.read(65536):
                    if not self.blackhole:
                        destination.write(data)
                        await destination.drain()

            forwards = {
                asyncio.create_task(forward(client_reader, backend_writer)),
                asyncio.create_task(forward(backend_reader, client_writer)),
            }
            pending: set[asyncio.Task[None]] = set()
            try:
                _, pending = await asyncio.wait(
                    forwards, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for task in forwards:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*forwards, return_exceptions=True)
                del pending
        except (ConnectionError, OSError):
            pass
        finally:
            self.writers.discard(client_writer)
            client_writer.close()
            if backend_writer is not None:
                self.writers.discard(backend_writer)
                backend_writer.close()
            await asyncio.gather(
                client_writer.wait_closed(),
                *([backend_writer.wait_closed()] if backend_writer is not None else []),
                return_exceptions=True,
            )

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
        for writer in list(self.writers):
            writer.close()
        if self.handlers:
            for task in list(self.handlers):
                task.cancel()
            await asyncio.gather(*list(self.handlers), return_exceptions=True)


class _LocalSSHServer(asyncssh.SSHServer):
    def __init__(self, control: _ServerControl) -> None:
        self._control = control

    def connection_made(self, conn) -> None:
        self._conn = conn
        self._control.connections.add(conn)
        self._control.connection_count += 1
        self._control.notify()

    def connection_lost(self, exc) -> None:
        if hasattr(self, "_conn"):
            self._control.connections.discard(self._conn)
        self._control.notify()

    def begin_auth(self, username: str) -> bool:
        # The server binds only to 127.0.0.1 and requires no production
        # credentials. AsyncSSH's client key is still supplied by the runtime.
        del username
        return False

    async def session_requested(self):
        control = self._control
        if control.session_gate is not None:
            control.held_sessions += 1
            control.notify()
            await control.session_gate.wait()
        if (
            control.max_sessions is not None
            and control.active_sessions >= control.max_sessions
        ):
            control.refused_sessions += 1
            control.notify()
            raise asyncssh.ChannelOpenError(
                OPEN_RESOURCE_SHORTAGE, "test MaxSessions limit reached"
            )

        control.active_sessions += 1
        control.notify()
        return _LocalSSHSession(control)


class _LocalSSHSession(asyncssh.SSHServerSession[str]):
    def __init__(self, control: _ServerControl) -> None:
        self._control = control
        self._channel: asyncssh.SSHServerChannel[str] | None = None
        self._command = ""
        self._closed = asyncio.Event()
        self._stdin_ended = asyncio.Event()
        self._counted = True

    @override
    def connection_made(self, chan: asyncssh.SSHServerChannel[str]) -> None:
        self._channel = chan

    def exec_requested(self, command: str) -> bool:
        self._command = command
        self._control.commands.append(command)
        self._control.notify()
        return True

    def session_started(self) -> None:
        self._control.start_task(self._serve())

    async def _serve(self) -> None:
        channel = self._channel
        assert channel is not None
        try:
            channel.write(mark_of(self._command))
            channel.write_stderr(mark_of(self._command))
            for marker in self._control.stream_releases:
                if marker in self._command:
                    channel.write(f"{marker}:ready\n")
                    await self._control.stream_releases[marker].wait()
                    if not self._closed.is_set():
                        channel.write(f"{marker}:finished\n")
                        channel.exit(0)
                    return

            extracts = self._command.startswith("tar xf")
            floods = extracts and self._control.tar_floods
            if "slow-reader" in self._command or (extracts and not floods):
                channel.pause_reading()
                await self._control.stdin_wanted.wait()
                channel.resume_reading()
                await self._stdin_ended.wait()
                channel.exit(0)
                return
            if floods or "endless-output" in self._command:
                datatype = EXTENDED_DATA_STDERR if "stderr" in self._command else None
                while not self._closed.is_set():
                    channel.write("A" * 65536, datatype)
                    await asyncio.sleep(0)
                return
            if "hang-forever" in self._command:
                await self._closed.wait()
                return
            if "once-token" in self._command:
                channel.write("once-token-ran\n")
            else:
                channel.write("command-ran\n")
            channel.exit(0)
        except (OSError, asyncssh.Error):
            # Closing a client transport while a server task is waking up is
            # expected in cancellation and blackhole tests.
            return

    def connection_lost(self, exc) -> None:
        del exc
        self._closed.set()
        if self._counted:
            self._counted = False
            self._control.active_sessions -= 1
            self._control.closed_sessions += 1
            self._control.notify()

    def eof_received(self) -> bool:
        self._stdin_ended.set()
        # Keep stdout open when a client half-closes stdin.
        return True

    def data_received(self, data, datatype) -> None:
        del datatype
        self._control.stdin_bytes += len(data)


@pytest.fixture
async def ssh_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    control = _ServerControl()
    server_key = asyncssh.generate_private_key("ssh-ed25519")
    acceptor = await asyncssh.create_server(
        lambda: _LocalSSHServer(control),
        host="127.0.0.1",
        port=0,
        server_host_keys=[server_key],
    )
    control.acceptors.append(acceptor)
    control.server_port = acceptor.get_port()
    control.port = control.server_port

    client_key_path = tmp_path / "client_key"
    asyncssh.generate_private_key("ssh-ed25519").write_private_key(client_key_path)
    client_key_path.chmod(0o600)

    runtime = object.__new__(QemuRuntime)
    runtime._ssh_states = {}
    runtime._host_key_cache = {}
    runtime._disk_dir = tmp_path
    runtime._ssh_key_path = client_key_path
    runtime._ssh_user = "root"
    runtime._ssh_timeout = 1
    runtime._get_workspace_vm_ip = MagicMock(return_value="127.0.0.1")

    async def connect_to_local_server(host: str, *args, **kwargs):
        # Leave all production AsyncSSH keyword arguments intact. Only select
        # the ephemeral loopback listener instead of the VM's ordinary port.
        conn = await _REAL_ASYNCSSH_CONNECT(host, *args, port=control.port, **kwargs)
        control.client_connections.append(conn)
        return conn

    monkeypatch.setattr(qemu_ssh.asyncssh, "connect", connect_to_local_server)
    try:
        yield runtime, control
    finally:
        for conn in control.client_connections:
            conn.close()
        await asyncio.gather(
            *(conn.wait_closed() for conn in control.client_connections),
            return_exceptions=True,
        )

        for relay in control.relays:
            await relay.close()
        for conn in list(control.connections):
            conn.close()
        for acceptor in control.acceptors:
            acceptor.close()
        await asyncio.gather(
            *(acceptor.wait_closed() for acceptor in control.acceptors),
            return_exceptions=True,
        )
        for task in list(control.tasks):
            task.cancel()
        if control.tasks:
            await asyncio.gather(*list(control.tasks), return_exceptions=True)
        assert not control.tasks
        assert not control.task_errors


async def _wait_until(predicate, *, timeout: float = 5.0) -> None:
    await eventually(predicate, timeout=timeout, interval=0.005)


async def _start_stream(runtime: QemuRuntime, marker: str) -> ProcessHandle:
    handle = await runtime.spawn_process("vm", ProcessLaunch(command=[marker]))
    first_chunk = await asyncio.wait_for(runtime.process_read(handle), timeout=5)
    assert first_chunk == f"{marker}:ready\n".encode()
    return handle


async def _finish_stream(
    runtime: QemuRuntime, control: _ServerControl, handle: ProcessHandle, marker: str
) -> None:
    closed_before = control.closed_sessions
    control.stream_releases[marker].set()
    assert await asyncio.wait_for(runtime.process_read(handle), timeout=5) == (
        f"{marker}:finished\n".encode()
    )
    assert await asyncio.wait_for(runtime.process_read(handle), timeout=5) == b""
    assert await asyncio.wait_for(runtime.process_wait(handle), timeout=5) == 0
    await _wait_until(lambda: control.closed_sessions == closed_before + 1)


async def test_channel_resource_shortage_does_not_close_parent_or_streams(
    ssh_harness,
) -> None:
    runtime, control = ssh_harness
    control.max_sessions = 2
    alpha = await _start_stream(runtime, "stream-alpha")
    beta = await _start_stream(runtime, "stream-beta")
    await control.wait_for(lambda: control.active_sessions == 2)
    state = runtime._ssh_state("vm")
    shared_connection = state.connection
    assert shared_connection is not None

    with pytest.raises(asyncssh.ChannelOpenError):
        await runtime.exec_command_wait("vm", ["refused-command"], max_output=4096)
    assert control.refused_sessions == 1
    await control.wait_for(lambda: len(control.connections) == 1)
    assert control.active_sessions == 2
    assert state.connection is shared_connection
    assert not shared_connection.is_closed()

    await _finish_stream(runtime, control, alpha, "stream-alpha")
    await _finish_stream(runtime, control, beta, "stream-beta")
    await control.wait_for(lambda: control.active_sessions == 0)
    assert not shared_connection.is_closed()


async def test_parallel_get_ssh_reconnects_after_real_disconnect_without_replay(
    ssh_harness,
) -> None:
    runtime, control = ssh_harness
    exit_code, output = await runtime.exec_command_wait(
        "vm", ["once-token"], max_output=4096
    )
    assert exit_code == 0
    assert "once-token-ran" in output
    assert sum("once-token" in command for command in control.commands) == 1

    old_connection = runtime._ssh_state("vm").connection
    assert old_connection is not None
    server_connection = next(iter(control.connections))
    server_connection.abort()
    await _wait_until(old_connection.is_closed)
    await _wait_until(lambda: not control.connections)

    connections = await asyncio.gather(*(runtime._get_ssh("vm") for _ in range(8)))
    replacement = connections[0]
    assert replacement is not old_connection
    assert all(conn is replacement for conn in connections)
    assert not replacement.is_closed()
    await _wait_until(lambda: control.connection_count == 2)
    assert sum("once-token" in command for command in control.commands) == 1


async def test_reconnect_rejects_a_real_changed_host_key(ssh_harness) -> None:
    runtime, control = ssh_harness
    exit_code, output = await runtime.exec_command_wait(
        "vm", ["once-token"], max_output=4096
    )
    assert exit_code == 0
    assert "once-token-ran" in output
    state = runtime._ssh_state("vm")
    old_connection = state.connection
    assert old_connection is not None

    next(iter(control.connections)).abort()
    await _wait_until(old_connection.is_closed)
    await _wait_until(lambda: not control.connections)

    changed_key_acceptor = await asyncssh.create_server(
        lambda: _LocalSSHServer(control),
        host="127.0.0.1",
        port=0,
        server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
    )
    control.acceptors.append(changed_key_acceptor)
    control.port = changed_key_acceptor.get_port()

    with pytest.raises(RuntimeError, match="SSH host key mismatch"):
        await runtime._get_ssh("vm")
    await _wait_until(lambda: control.connection_count == 2)
    await _wait_until(lambda: not control.connections)
    assert state.connection is None
    assert sum("once-token" in command for command in control.commands) == 1


def _keepalive_replies(caplog: pytest.LogCaptureFixture) -> int:
    """Keepalive replies the client received (AsyncSSH logs each one)."""
    return sum(
        record.getMessage().endswith("Got keepalive response")
        for record in caplog.records
    )


async def test_keepalive_survives_exec_channel_refusals(
    ssh_harness, caplog: pytest.LogCaptureFixture
) -> None:
    runtime, control = ssh_harness
    caplog.set_level(logging.DEBUG, logger="asyncssh")
    # A fresh transport runs its session-cap probe before any refusal.
    shared_connection = await runtime._get_ssh("vm")
    control.max_sessions = 0
    # A keepalive every 20 ms. Up to 100 may go unanswered before AsyncSSH
    # drops the transport, so a busy host cannot end it while the test waits
    # for replies; detecting a dead transport is the blackhole test's job.
    shared_connection.set_keepalive(0.02, 100)

    with pytest.raises(asyncssh.ChannelOpenError):
        await runtime.exec_command_wait("vm", ["refused-command"], max_output=4096)
    await control.wait_for(lambda: control.refused_sessions == 1)
    await _wait_until(lambda: len(control.connections) == 1)

    # The transport keeps answering keepalives after the refusal.
    replies = _keepalive_replies(caplog)
    await _wait_until(lambda: _keepalive_replies(caplog) >= replies + 3)
    state = runtime._ssh_state("vm")
    assert state.connection is shared_connection
    assert not shared_connection.is_closed()
    assert await runtime._get_ssh("vm") is shared_connection


async def test_keepalive_detects_a_real_blackholed_transport_without_replay(
    ssh_harness,
) -> None:
    runtime, control = ssh_harness
    relay = _TCPRelay(control.server_port)
    control.port = await relay.start()
    control.relays.append(relay)

    exit_code, output = await runtime.exec_command_wait(
        "vm", ["once-token"], max_output=4096
    )
    assert exit_code == 0
    assert "once-token-ran" in output
    old_connection = runtime._ssh_state("vm").connection
    assert old_connection is not None
    old_connection.set_keepalive(0.03, 1)

    # TCP remains established while the relay silently drops both directions,
    # so only SSH's protocol keepalive detects the dead path.
    relay.blackhole = True
    await _wait_until(old_connection.is_closed)
    await _wait_until(lambda: not control.connections)
    relay.blackhole = False

    replacement = await runtime._get_ssh("vm")
    assert replacement is not old_connection
    exit_code, output = await runtime.exec_command_wait(
        "vm", ["after-blackhole"], max_output=4096
    )
    assert exit_code == 0
    assert "command-ran" in output
    await _wait_until(lambda: control.connection_count == 2)
    assert sum("once-token" in command for command in control.commands) == 1


@pytest.mark.parametrize("stdin", [None, b"secret"])
@pytest.mark.parametrize("command", ["endless-output", "endless-output-stderr"])
async def test_endless_guest_output_closes_the_channel_at_the_limit(
    ssh_harness, command: str, stdin: bytes | None
) -> None:
    """A guest flooding stdout or stderr cannot grow runner memory."""
    runtime, control = ssh_harness
    await runtime.exec_command_wait("vm", ["warm-up"], max_output=4096)
    await control.wait_for(lambda: control.active_sessions == 0)
    closed = control.closed_sessions
    if stdin is None:
        call = runtime.exec_command_wait("vm", [command], max_output=256 * 1024)
    else:
        call = runtime.exec_with_input("vm", [command], stdin, max_output=256 * 1024)
    with pytest.raises(CommandOutputLimitError, match="exceeded 262144 bytes"):
        await asyncio.wait_for(call, 5)
    await control.wait_for(lambda: control.closed_sessions == closed + 1)
    assert control.active_sessions == 0
    exit_code, output = await runtime.exec_command_wait(
        "vm", ["once-token"], max_output=4096
    )
    assert (exit_code, output) == (0, "once-token-ran\n")


_MIB = 1024 * 1024


async def test_a_large_upload_is_read_only_as_fast_as_the_guest_takes_it(
    ssh_harness,
) -> None:
    runtime, control = ssh_harness
    read = 0

    async def blocks():
        nonlocal read
        for _ in range(32):
            read += _MIB // 2
            yield b"a" * (_MIB // 2)

    upload = asyncio.create_task(runtime.put_archive("vm", "/workspace", blocks()))
    await _wait_until(lambda: read >= _MIB)
    await asyncio.sleep(0.1)
    # Only the SSH receive window (2 MiB) and one block are on their way.
    assert read <= 4 * _MIB
    assert not upload.done()

    control.stdin_wanted.set()
    await asyncio.wait_for(upload, 10)
    assert control.stdin_bytes == read == 16 * _MIB


@pytest.mark.parametrize("path", ["endless-output", "endless-output-stderr"])
async def test_a_guest_that_prints_without_end_fails_the_upload(
    ssh_harness, path: str
) -> None:
    """The guest decides what its own programs print, ``mkdir`` included."""
    runtime, control = ssh_harness
    closed = await _warmed_up(runtime, control)
    with pytest.raises(CommandOutputLimitError):
        await asyncio.wait_for(runtime.put_archive("vm", path, b"archive"), 5)
    await control.wait_for(lambda: control.closed_sessions == closed + 1)
    assert control.active_sessions == 0


async def test_a_tar_that_prints_without_end_fails_the_upload(ssh_harness) -> None:
    runtime, control = ssh_harness
    control.tar_floods = True
    with pytest.raises(CommandOutputLimitError):
        await asyncio.wait_for(runtime.put_archive("vm", "/workspace", b"archive"), 5)
    await control.wait_for(lambda: control.active_sessions == 0)


@pytest.mark.parametrize("size", [1024, 8 * _MIB], ids=["at the end", "midway"])
async def test_a_guest_that_stops_taking_an_upload_fails_it(
    ssh_harness, monkeypatch: pytest.MonkeyPatch, size: int
) -> None:
    runtime, control = ssh_harness
    monkeypatch.setattr(qemu_guest_exec, "_UPLOAD_STALL_TIMEOUT", 0.3)
    with pytest.raises(RuntimeError, match="stopped taking the upload"):
        await asyncio.wait_for(runtime.put_archive("vm", "/workspace", b"a" * size), 5)
    # The server notices the closed channel once it reads again.
    control.stdin_wanted.set()
    await control.wait_for(lambda: control.active_sessions == 0)


async def test_stream_input_waits_for_a_slow_guest_process(ssh_harness) -> None:
    runtime, control = ssh_harness
    handle = await runtime.spawn_process("vm", ProcessLaunch(command=["slow-reader"]))
    written = 0

    async def write() -> None:
        nonlocal written
        for _ in range(16):
            await runtime.process_write(handle, b"a" * _MIB)
            written += 1
        await runtime.process_write_eof(handle)

    writer = asyncio.create_task(write())
    await _wait_until(lambda: written >= 1)
    await asyncio.sleep(0.1)
    assert written <= 4
    control.stdin_wanted.set()
    await asyncio.wait_for(writer, 10)
    assert await asyncio.wait_for(runtime.process_wait(handle), 5) == 0
    assert control.stdin_bytes == 16 * _MIB


async def test_a_paused_guest_process_keeps_its_stream(
    ssh_harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wait stays below the backend's acknowledgement timeout."""
    monkeypatch.setattr(qemu_guest_exec, "_STDIN_DRAIN_TIMEOUT", 0.02)
    runtime, control = ssh_harness
    handle = await runtime.spawn_process("vm", ProcessLaunch(command=["slow-reader"]))
    for _ in range(4):
        await asyncio.wait_for(runtime.process_write(handle, b"a" * _MIB), 5)
    await runtime.process_write_eof(handle)
    control.stdin_wanted.set()
    assert await asyncio.wait_for(runtime.process_wait(handle), 5) == 0
    assert control.stdin_bytes == 4 * _MIB


async def _warmed_up(runtime: QemuRuntime, control: _ServerControl) -> int:
    """Open the shared transport; return the closed session count."""
    await runtime.exec_command_wait("vm", ["warm-up"], max_output=4096)
    await control.wait_for(lambda: control.active_sessions == 0)
    return control.closed_sessions


def _hang(runtime: QemuRuntime) -> asyncio.Task[tuple[int, str]]:
    return asyncio.create_task(
        runtime.exec_command_wait("vm", ["hang-forever"], max_output=4096)
    )


async def _cancel(caller: asyncio.Task[tuple[int, str]]) -> None:
    """The caller's deadline passes: cancel it as asyncio.wait_for does."""
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller


async def test_deadline_closes_a_hanging_guest_command(
    ssh_harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cancelling the caller ends the guest command instead of leaking it."""
    runtime, control = ssh_harness
    closed = await _warmed_up(runtime, control)
    reading = asyncio.Event()

    async def read_bounded(process, *arguments) -> tuple[bytes, bytes]:
        reading.set()
        return await qemu_ssh.read_bounded(process, *arguments)

    monkeypatch.setattr(qemu_guest_exec, "read_bounded", read_bounded)
    caller = _hang(runtime)
    await asyncio.wait_for(reading.wait(), timeout=5)

    await _cancel(caller)
    await control.wait_for(lambda: control.closed_sessions == closed + 1)
    assert control.active_sessions == 0


async def test_a_deadline_while_the_guest_accepts_the_command_closes_its_channel(
    ssh_harness,
) -> None:
    """AsyncSSH keeps a channel open whose opener is cancelled before the reply."""
    runtime, control = ssh_harness
    closed = await _warmed_up(runtime, control)
    caller = _hang(runtime)
    # The guest accepted the command; its reply is still on the way.
    await control.wait_for(
        lambda: any("hang-forever" in command for command in control.commands)
    )

    await _cancel(caller)
    await control.wait_for(lambda: control.closed_sessions == closed + 1)
    assert control.active_sessions == 0


async def test_a_deadline_while_the_channel_opens_closes_it_once_open(
    ssh_harness,
) -> None:
    runtime, control = ssh_harness
    closed = await _warmed_up(runtime, control)
    control.session_gate = asyncio.Event()
    caller = _hang(runtime)
    await control.wait_for(lambda: control.held_sessions == 1)

    await _cancel(caller)
    # The guest opens the channel only now, after the caller is gone.
    control.session_gate.set()
    await control.wait_for(lambda: control.closed_sessions == closed + 1)
    assert control.active_sessions == 0
    assert any("hang-forever" in command for command in control.commands)


async def test_output_within_the_limit_is_returned(ssh_harness) -> None:
    runtime, _control = ssh_harness
    exit_code, output = await runtime.exec_command_wait(
        "vm", ["once-token"], max_output=len("once-token-ran\n")
    )
    assert (exit_code, output) == (0, "once-token-ran\n")
