"""TCP connections of guests as channels of a real, localhost-only SSH server."""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import socket
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from unittest.mock import AsyncMock

import asyncssh
import pytest
from asyncssh.constants import (
    OPEN_ADMINISTRATIVELY_PROHIBITED,
    OPEN_CONNECT_FAILED,
    OPEN_UNKNOWN_CHANNEL_TYPE,
)
from typing_extensions import override

from src.runtime.base import TcpForwardingRefusedError
from src.runtime.qemu import guest_tcp
from src.runtime.qemu.guest_os import LINUX, WINDOWS, guest_for
from src.runtime.qemu.runtime import QemuRuntime
from tests.support.waiting import eventually


class _Guest(asyncssh.SSHServer):
    """A guest's SSH server that connects to servers on its loopback."""

    def __init__(self) -> None:
        self.refusal: int | None = None
        self.requested: list[tuple[str, int]] = []
        self.commands: list[str | None] = []
        self.reset: Callable[[], object] = lambda: None

    @override
    def begin_auth(self, username: str) -> bool:
        return False

    @override
    def connection_requested(
        self, dest_host: str, dest_port: int, orig_host: str, orig_port: int
    ) -> bool:
        self.requested.append((dest_host, dest_port))
        if self.refusal is not None:
            raise asyncssh.ChannelOpenError(self.refusal, "forwarding is off")
        return True

    async def run(self, process: asyncssh.SSHServerProcess[str]) -> None:
        self.commands.append(process.command)
        self.reset()
        process.exit(0)


class _App:
    """A server in the guest: answers once its client half-closed."""

    def __init__(self) -> None:
        self.reads = asyncio.Event()
        self.reads.set()
        self.closed = 0
        self.port = 0
        self.received = 0

    async def serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await self.reads.wait()
            received = await reader.read()
            self.received += len(received)
            writer.write(b"got " + received)
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            self.closed += 1
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


@pytest.fixture
async def app() -> AsyncIterator[_App]:
    app = _App()
    server = await asyncio.start_server(app.serve, "127.0.0.1", 0)
    app.port = server.sockets[0].getsockname()[1]
    yield app
    app.reads.set()
    server.close()
    await server.wait_closed()


@pytest.fixture
async def guest() -> AsyncIterator[tuple[QemuRuntime, _Guest, asyncssh.SSHAcceptor]]:
    guest = _Guest()
    acceptor = await asyncssh.create_server(
        lambda: guest,
        "127.0.0.1",
        0,
        server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
        process_factory=guest.run,
    )
    ssh = await asyncssh.connect(
        "127.0.0.1",
        acceptor.get_port(),
        known_hosts=None,
        username="root",
        client_keys=None,
        config=None,
    )
    runtime = object.__new__(QemuRuntime)
    runtime._get_ssh = AsyncMock(return_value=ssh)
    runtime._resolve_guest = AsyncMock(return_value=guest_for(LINUX))
    runtime._stuck = {}
    yield runtime, guest, acceptor
    ssh.close()
    acceptor.close()
    await asyncio.gather(ssh.wait_closed(), acceptor.wait_closed())
    release(runtime)
    await eventually(lambda: runtime._stuck == {})


@pytest.fixture
def holding(monkeypatch) -> None:
    """The server holds cut connections, as OpenSSH does, until :func:`release`."""
    monkeypatch.setattr(guest_tcp, "_CLOSE_TIMEOUT", 0.05)
    monkeypatch.setattr(guest_tcp, "_FIRST_PAUSE", 0.01)
    monkeypatch.setattr(guest_tcp._Session, "connection_lost", lambda *_: None)


def release(runtime: QemuRuntime) -> None:
    for stuck in runtime._stuck.values():
        for connection in stuck.connections:
            connection.session.ended = True
        stuck.added.set()


async def hang(runtime: QemuRuntime, port: int) -> None:
    """Close a connection to an app that does not read what it was sent."""
    handle = await runtime.open_tcp("vm", "127.0.0.1", port)
    await runtime.process_write(handle, b"x" * 8 * 1024 * 1024)
    await runtime.process_close(handle)


async def test_a_connection_carries_bytes_both_ways(guest, app) -> None:
    runtime, server, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", app.port)
    body = bytes(range(256)) * 1024
    await runtime.process_write(handle, body)
    await runtime.process_write(handle, b"")
    await runtime.process_write_eof(handle)

    received = b""
    while chunk := await asyncio.wait_for(runtime.process_read(handle), 5):
        received += chunk
    assert received == b"got " + body
    assert server.requested == [("127.0.0.1", app.port)]
    # A connection has neither an error stream nor an exit code.
    assert await runtime.process_read(handle, "stderr") == b""
    assert await runtime.process_wait(handle) is None
    assert await runtime.process_close(handle) is None


async def test_a_closed_connection_reaches_the_app_and_stays_closed(guest, app) -> None:
    runtime, _, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", app.port)
    await runtime.process_detach(handle)
    await eventually(lambda: app.closed == 1)
    await runtime.process_close(handle)
    await runtime.process_write(handle, b"late")
    await runtime.process_write_eof(handle)
    assert await runtime.process_read(handle) == b""


async def test_a_peer_that_stopped_reading_does_not_hold_a_close(
    guest, app, monkeypatch
) -> None:
    monkeypatch.setattr(guest_tcp, "_CLOSE_TIMEOUT", 0.05)
    app.reads.clear()
    runtime, _, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", app.port)
    body = b"x" * 32 * 1024 * 1024
    await runtime.process_write(handle, body)
    blocked_read = asyncio.create_task(runtime.process_read(handle))
    await asyncio.wait_for(runtime.process_close(handle), 5)
    # Nothing stays behind in the runner while the app hangs, ...
    assert await asyncio.wait_for(blocked_read, 5) == b""
    assert handle.handle.writer.channel.get_write_buffer_size() == 0
    app.reads.set()
    await eventually(lambda: app.closed == 1)
    # ... and it never gets the rest of the request that was given up.
    assert 0 < app.received < len(body)


@pytest.mark.usefixtures("holding")
async def test_the_guest_resets_connections_its_server_still_holds(guest, app) -> None:
    app.reads.clear()
    runtime, server, _ = guest

    def reset() -> None:
        if len(server.commands) >= 3:  # The app answers nobody only by then.
            release(runtime)

    await asyncio.gather(*(hang(runtime, app.port) for _ in range(3)))
    [stuck] = runtime._stuck.values()
    assert len(stuck.held()) == 3
    server.reset = reset
    await asyncio.wait_for(stuck.resetting, 5)
    assert runtime._stuck == {}
    assert set(server.commands) == {guest_tcp._reset_command([app.port])}


@pytest.mark.usefixtures("holding")
async def test_a_guest_out_of_sessions_is_asked_again(guest, app, monkeypatch) -> None:
    app.reads.clear()
    runtime, server, _ = guest
    server.reset = lambda: release(runtime)
    run, refusals = runtime._run_guest, iter(range(2))

    async def busy_run(*args, **kwargs):
        if next(refusals, None) is not None:
            raise asyncssh.ChannelOpenError(OPEN_CONNECT_FAILED, "open failed")
        return await run(*args, **kwargs)

    monkeypatch.setattr(runtime, "_run_guest", busy_run)
    await hang(runtime, app.port)
    await eventually(lambda: runtime._stuck == {})
    assert len(server.commands) == 1


async def test_a_connection_that_closes_by_itself_is_not_reset(guest, app) -> None:
    runtime, server, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", app.port)
    await runtime.process_write(handle, b"x")
    await runtime.process_close(handle)
    assert server.commands == []


async def test_a_cut_connection_keeps_no_unread_answer(guest, monkeypatch) -> None:
    monkeypatch.setattr(guest_tcp, "_CLOSE_TIMEOUT", 0.05)
    done = asyncio.Event()

    async def only_answer(
        _: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(b"y" * 4 * 1024 * 1024)
        await done.wait()
        writer.close()

    server = await asyncio.start_server(only_answer, "127.0.0.1", 0, limit=1)
    runtime, _, _ = guest
    handle = await runtime.open_tcp(
        "vm", "127.0.0.1", server.sockets[0].getsockname()[1]
    )
    await runtime.process_write(handle, b"x" * 16 * 1024 * 1024)
    session = handle.handle.session
    await eventually(lambda: session._recv_buf_len > 1024 * 1024)
    await runtime.process_close(handle)
    assert session._recv_buf_len == 0
    done.set()
    server.close()


def _may_reset_connections() -> bool:
    [line] = [
        line
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith("CapEff:")
    ]
    net_admin = 1 << 12
    return bool(int(line.split()[1], 16) & net_admin) and shutil.which("ss") is not None


@pytest.mark.skipif(not _may_reset_connections(), reason="needs CAP_NET_ADMIN and ss")
async def test_the_command_resets_only_abandoned_connections_somebody_answers() -> None:
    apps = [socket.create_server(("127.0.0.1", 0)) for _ in range(2)]
    port, other_port = (app.getsockname()[1] for app in apps)

    def connect(app: socket.socket) -> tuple[socket.socket, socket.socket]:
        # This process holds the connections, as sshd does in a guest.
        held = socket.create_connection(app.getsockname())
        peer = app.accept()[0]
        peer.settimeout(5)
        return held, peer

    abandoned, reading, live, half_closed = (connect(apps[0]) for _ in range(4))
    other = connect(apps[1])
    for held, _ in (abandoned, reading, other):
        held.shutdown(socket.SHUT_RD)
    for _, peer in (abandoned, live, half_closed, other):
        peer.send(b"answer")
    half_closed[1].shutdown(socket.SHUT_WR)
    # A process beside the server, with a connection in the same state.
    stranger = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import socket, sys\n"
        f"held = socket.create_connection(('127.0.0.1', {port}))\n"
        "held.shutdown(socket.SHUT_RD)\n"
        "held.send(b'.')\n"
        "sys.stdin.read()\n",
        stdin=asyncio.subprocess.PIPE,
    )
    strange_peer = await asyncio.to_thread(lambda: apps[0].accept()[0])
    assert strange_peer.recv(1) == b"."
    strange_peer.send(b"answer")

    process = await asyncio.create_subprocess_shell(
        guest_tcp._reset_command([port, 9]), stdout=asyncio.subprocess.DEVNULL
    )
    assert await asyncio.wait_for(process.wait(), 10) == 0

    with pytest.raises(ConnectionError):
        abandoned[1].recv(1)
    for held, peer in (reading, live, half_closed, other):
        held.send(b"more")
        assert peer.recv(4) == b"more"
    strange_peer.send(b"answer")  # Not reset either.
    await stranger.communicate()
    for connection in (abandoned, reading, live, half_closed, other):
        for end in connection:
            end.close()
    for end in (strange_peer, *apps):
        end.close()
    assert other_port != port


@pytest.mark.usefixtures("holding")
async def test_a_guest_with_many_stuck_connections_gets_relays(
    guest, app, monkeypatch
) -> None:
    monkeypatch.setattr(guest_tcp, "_MAX_STUCK", 2)
    app.reads.clear()
    runtime, _, _ = guest
    for _ in range(2):
        await hang(runtime, app.port)
    with pytest.raises(TcpForwardingRefusedError, match="stuck"):
        await runtime.open_tcp("vm", "127.0.0.1", app.port)
    release(runtime)
    app.reads.set()
    await runtime.process_close(await runtime.open_tcp("vm", "127.0.0.1", app.port))


async def test_an_upload_the_app_refused_closes_without_an_error(guest) -> None:
    async def refuse(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read(1)
        writer.write(b"too large")
        writer.close()

    server = await asyncio.start_server(refuse, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    runtime, _, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", port)
    await runtime.process_write(handle, b"x" * 16 * 1024 * 1024)
    while await asyncio.wait_for(runtime.process_read(handle), 5):
        pass
    await asyncio.wait_for(handle.handle.writer.channel.wait_closed(), 5)
    await runtime.process_close(handle)
    assert runtime._stuck == {}
    server.close()


async def test_unsent_data_still_reaches_a_slow_app(guest, app) -> None:
    app.reads.clear()
    runtime, _, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", app.port)
    body = b"x" * 32 * 1024 * 1024
    await runtime.process_write(handle, body)
    closing = asyncio.create_task(runtime.process_close(handle))
    await asyncio.sleep(0.05)
    app.reads.set()
    await asyncio.wait_for(closing, 5)
    await eventually(lambda: app.closed == 1)
    assert app.received == len(body)


@pytest.mark.parametrize(
    "code", [OPEN_ADMINISTRATIVELY_PROHIBITED, OPEN_UNKNOWN_CHANNEL_TYPE]
)
async def test_guests_without_forwarding_ask_for_a_relay(guest, code) -> None:
    runtime, server, _ = guest
    server.refusal = code
    with pytest.raises(TcpForwardingRefusedError, match="forwarding is off"):
        await runtime.open_tcp("vm", "127.0.0.1", 80)


async def test_windows_guests_keep_the_relay(guest, app) -> None:
    runtime, server, _ = guest
    runtime._resolve_guest = AsyncMock(return_value=guest_for(WINDOWS))
    with pytest.raises(TcpForwardingRefusedError, match="Windows"):
        await runtime.open_tcp("vm", "127.0.0.1", app.port)
    assert server.requested == []


async def test_a_refused_connection_needs_no_relay(guest, app) -> None:
    runtime, _, _ = guest
    unused = await asyncio.start_server(app.serve, "127.0.0.1", 0)
    port = unused.sockets[0].getsockname()[1]
    unused.close()
    await unused.wait_closed()
    with pytest.raises(RuntimeError, match=f"connect to 127.0.0.1:{port} failed") as e:
        await runtime.open_tcp("vm", "127.0.0.1", port)
    assert not isinstance(e.value, TcpForwardingRefusedError)


async def test_a_late_connection_is_closed_once_open(guest, app, monkeypatch) -> None:
    runtime, _, _ = guest
    monkeypatch.setattr(guest_tcp, "_CONNECT_TIMEOUT", 0.05)
    opened = asyncio.Event()
    dial = guest_tcp._dial

    async def slow_dial(ssh, host, port):
        connection = await dial(ssh, host, port)
        opened.set()
        await asyncio.sleep(0.1)
        return connection

    monkeypatch.setattr(guest_tcp, "_dial", slow_dial)
    with pytest.raises(RuntimeError, match="timed out"):
        await runtime.open_tcp("vm", "127.0.0.1", app.port)
    assert opened.is_set()
    await eventually(lambda: app.closed == 1)


async def test_a_lost_transport_ends_its_connections(guest, app) -> None:
    runtime, _, _ = guest
    handle = await runtime.open_tcp("vm", "127.0.0.1", app.port)
    ssh = await runtime._get_ssh("vm")
    ssh.abort()
    assert await asyncio.wait_for(runtime.process_read(handle), 5) == b""
    with pytest.raises(RuntimeError, match="stream write failed"):
        await runtime.process_write(handle, b"late")
    await asyncio.wait_for(runtime.process_close(handle), 5)
