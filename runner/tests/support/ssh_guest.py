"""A guest behind a real SSH server on this host, and a runtime connected to it.

Commands of the runtime run as this user's processes, exactly as it quotes them;
what a session leaves running is killed with it, as Windows servers do.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
from collections.abc import AsyncGenerator
from typing import Protocol

import asyncssh
from typing_extensions import override

from src.runtime.base import RuntimeStatus
from src.runtime.qemu.guest_os import LINUX, GuestOS, guest_for
from src.runtime.qemu.guest_process import QemuGuestProcess
from tests.support.qemu import without_processes
from tests.support.runtime import ProbedRuntime
from tests.support.waiting import eventually


def mark_of(command: str) -> str:
    """Return what a login shell prints first for a command of the runner."""
    found = re.search(r"; printf (\w+); ", command)
    return found[1] if found else ""


def ended_stream(output: bytes = b"") -> asyncio.StreamReader:
    """Return a stream of a guest command that printed *output* and ended."""
    stream = asyncio.StreamReader()
    stream.feed_data(output)
    stream.feed_eof()
    return stream


class SshGuest:
    """The server's switches, and what it saw."""

    def __init__(self) -> None:
        #: What the login shell runs before every command, as its ``.bashrc``.
        self.profile = ""
        #: Whether clients may connect to Unix sockets, as OpenSSH calls it.
        self.streamlocal = True
        #: Whether programs never learn that their input ended.
        self.loses_eof = False
        #: How many clients that ask for a socket lose their transport instead.
        self.cuts_at_socket = 0
        self.commands: list[str] = []
        self.sockets: list[str] = []
        self.connections: list[asyncssh.SSHServerConnection] = []
        self.sessions: set[asyncio.subprocess.Process] = set()
        self.server: asyncssh.SSHAcceptor | None = None

    async def start(self) -> None:
        """Listen on a free port of this host only."""
        self.server = await asyncssh.create_server(
            lambda: _Server(self),
            "127.0.0.1",
            0,
            server_host_keys=[asyncssh.generate_private_key("ssh-ed25519")],
            process_factory=self._run,
            encoding=None,
        )

    async def stop(self) -> None:
        """Stop listening and end every connection."""
        server, self.server = self.server, None
        if server is not None:
            server.close()
            self.disconnect()
            await server.wait_closed()
        await eventually(lambda: not self.sessions)

    def disconnect(self) -> None:
        """Cut every connection without a word, as a crashed host does."""
        for connection in list(self.connections):
            connection.abort()

    async def connect(self) -> asyncssh.SSHClientConnection:
        """Open a transport to the server."""
        if self.server is None:
            raise ConnectionRefusedError("The guest is off")
        return await asyncssh.connect(
            "127.0.0.1",
            self.server.get_port(),
            username="root",
            known_hosts=None,
            client_keys=[],
            config=[],
        )

    async def _run(self, process: asyncssh.SSHServerProcess[bytes]) -> None:
        """Run a session's command until it ends or the session does."""
        command = process.command or ""
        self.commands.append(command)
        program = await asyncio.create_subprocess_exec(
            "/bin/bash",
            "-c",
            f"{self.profile}\n{command}",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        self.sessions.add(program)
        work = [
            asyncio.create_task(
                _feed(process.stdin, program.stdin, ends=not self.loses_eof)
            ),
            asyncio.create_task(self._serve(process, program)),
            asyncio.create_task(process.wait_closed()),
        ]
        try:
            await asyncio.wait(work[1:], return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in work:
                task.cancel()
            await asyncio.gather(*work, return_exceptions=True)
            with contextlib.suppress(ProcessLookupError):
                os.killpg(program.pid, signal.SIGKILL)
            # Pipes close once what they still held was read.
            await asyncio.gather(_drop(program.stdout), _drop(program.stderr))
            await program.wait()
            self.sessions.discard(program)

    @staticmethod
    async def _serve(
        process: asyncssh.SSHServerProcess[bytes], program: asyncio.subprocess.Process
    ) -> None:
        """Send a program's output and its exit code."""
        await asyncio.gather(
            _feed(program.stdout, process.stdout, ends=False),
            _feed(program.stderr, process.stderr, ends=False),
        )
        process.exit(await program.wait())
        await process.wait_closed()


class _Reader(Protocol):
    async def read(self, n: int, /) -> bytes: ...


class _Writer(Protocol):
    def write(self, data: bytes, /) -> None: ...

    async def drain(self) -> None: ...

    def write_eof(self) -> None: ...


async def _drop(source: asyncio.StreamReader | None) -> None:
    assert source is not None
    while await source.read(64 * 1024):
        pass


async def _feed(
    source: _Reader | None, target: _Writer | None, *, ends: bool = True
) -> None:
    """Copy a stream and its end; both outputs of a session have only one."""
    assert source is not None
    assert target is not None
    with contextlib.suppress(OSError, asyncssh.Error):
        while data := await source.read(64 * 1024):
            target.write(data)
            await target.drain()
        if ends:
            target.write_eof()


class _Server(asyncssh.SSHServer):
    """Accept everybody: the server listens on the loopback device only."""

    def __init__(self, guest: SshGuest) -> None:
        self._guest = guest
        self._connection: asyncssh.SSHServerConnection | None = None

    @override
    def connection_made(self, conn: asyncssh.SSHServerConnection) -> None:
        self._connection = conn
        self._guest.connections.append(conn)

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        if self._connection is not None:
            self._guest.connections.remove(self._connection)

    @override
    def begin_auth(self, username: str) -> bool:
        return False

    @override
    def unix_connection_requested(self, dest_path: str) -> bool:
        self._guest.sockets.append(dest_path)
        if self._guest.cuts_at_socket and self._connection is not None:
            self._guest.cuts_at_socket -= 1
            self._connection.abort()
            return False
        return self._guest.streamlocal


class SshRuntime(QemuGuestProcess, ProbedRuntime):
    """The runner's managed processes over a real SSH transport."""

    def __init__(self, guest: SshGuest, system: str = LINUX) -> None:
        # Everything a real runtime prepares on its host is left out.
        without_processes(self)
        self.guest = guest
        self.system = guest_for(system)
        #: The power state the hypervisor reports.
        self.status = "running"
        self.transport: asyncssh.SSHClientConnection | None = None

    @override
    async def _get_ssh(self, instance_id: str) -> asyncssh.SSHClientConnection:
        if self.transport is None or self.transport.is_closed():
            try:
                self.transport = await self.guest.connect()
            except OSError as exc:
                raise RuntimeError("SSH reconnect failed") from exc
        return self.transport

    @override
    async def _resolve_guest(self, instance_id: str) -> GuestOS:
        return self.system

    @override
    async def get_workspace_status(self, instance_id: str) -> RuntimeStatus:
        return RuntimeStatus(instance_id, self.status)

    async def close(self) -> None:
        """End this runner's side."""
        if self.transport is not None:
            self.transport.close()
            await self.transport.wait_closed()


@contextlib.asynccontextmanager
async def ssh_guest() -> AsyncGenerator[SshGuest]:
    """Run a guest's SSH server."""
    guest = SshGuest()
    await guest.start()
    try:
        yield guest
    finally:
        await guest.stop()
