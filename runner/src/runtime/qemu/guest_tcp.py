"""TCP connections inside guests as channels of the shared SSH transport.

The guest's SSH server resolves the host and connects (``direct-tcpip``), so
the connection starts in the guest like one of its own processes would, but no
guest process has to be started, watched and killed for it.

The server ends a closed connection only once the app has read all it was sent,
and reads nothing more from it. An app that answers without reading would block
forever, so the guest resets such connections, as TCP does when somebody answers
a client that has left.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable
from dataclasses import dataclass, field

import asyncssh
import structlog
from asyncssh.constants import (
    OPEN_ADMINISTRATIVELY_PROHIBITED,
    OPEN_UNKNOWN_CHANNEL_TYPE,
)
from asyncssh.stream import SSHTCPStreamSession
from typing_extensions import override

from src.config import RunnerSettings
from src.runtime.base import ProcessHandle, TcpForwardingRefusedError

from .guest_os import WINDOWS
from .guest_process import QemuGuestProcess
from .ssh import open_channel

logger = structlog.get_logger(__name__)

#: Longest a guest may take to connect (as the in-guest relay program allows).
_CONNECT_TIMEOUT = 15.0
#: How long unsent data may still leave before a closed connection is cut.
_CLOSE_TIMEOUT = 5.0
#: Cut connections per guest that its server may still hold, each with a file
#: descriptor (it has 1024) and up to 2 MiB. With more of them, relay processes
#: connect instead: they leave nothing behind.
_MAX_STUCK = 200
#: Pauses between two looks for connections to reset; each is twice as long.
_FIRST_PAUSE = 1.0
_LONGEST_PAUSE = 60.0
#: Resets connections that the server of this transport (the shell's parent)
#: holds although their channels are closed: it receives nothing more from them
#: (``-->``), which was not the app's wish (established). One without unread
#: data stays: its app does not wait for anybody and may still be reading.
_RESET_COMMAND = (
    "ss -tnepH state established '( {ports} )' | grep -F \"pid=$PPID,\""
    " | grep -F -e '-->' | while read -r unread _ local peer _; do"
    ' [ "$unread" = 0 ] || ss -KtnH src "$local" dst "$peer"; done'
)
#: Answers of guests whose SSH server does not forward connections.
_FORWARDING_REFUSED = (OPEN_ADMINISTRATIVELY_PROHIBITED, OPEN_UNKNOWN_CHANNEL_TYPE)


def _reset_command(ports: Iterable[int]) -> str:
    """Return the command that resets abandoned connections to *ports*."""
    return _RESET_COMMAND.format(
        ports=" or ".join(f"dport = :{port}" for port in sorted(ports))
    )


class _Session(SSHTCPStreamSession[bytes]):
    """The receiving side of a connection; knows once its channel is gone."""

    ended: bool = False

    @override
    def connection_lost(self, exc: Exception | None) -> None:
        super().connection_lost(exc)
        self.ended = True


@dataclass(frozen=True)
class _GuestConnection:
    """An open TCP connection of a guest."""

    ssh: asyncssh.SSHClientConnection
    port: int
    session: _Session
    reader: asyncssh.SSHReader[bytes]
    writer: asyncssh.SSHWriter[bytes]

    def close(self) -> None:
        """Close the channel once buffered data is sent."""
        self.writer.close()

    async def finish(self) -> None:
        """Send buffered data, close the channel and wait for its end.

        Cancelling this leaves unsent data to :meth:`cut`, which after an
        early :meth:`close` could no longer discard it.
        """
        channel = self.writer.channel
        if channel.get_write_buffer_size():  # Fails on channels that are gone.
            channel.set_write_buffer_limits(0)
            await self.writer.drain()
        self.close()
        await self.writer.wait_closed()

    async def cut(self) -> None:
        """Close the channel now and drop all its data; end blocked reads."""
        self.writer.channel.abort()
        self.session.eof_received()
        with contextlib.suppress(asyncssh.Error, OSError):
            await self.reader.read()


@dataclass(eq=False)
class _StuckConnections:
    """Cut connections of a transport that the guest's server still holds."""

    connections: list[_GuestConnection] = field(default_factory=list[_GuestConnection])
    added: asyncio.Event = field(default_factory=asyncio.Event)
    #: Resets them; ends with the last one.
    resetting: asyncio.Task[None] | None = None

    def held(self) -> list[_GuestConnection]:
        """Forget connections that ended; return the others."""
        self.connections = [c for c in self.connections if not c.session.ended]
        return self.connections


async def _dial(
    ssh: asyncssh.SSHClientConnection, host: str, port: int
) -> _GuestConnection:
    """Let the guest behind *ssh* connect to ``host:port``."""
    # As asyncssh's ``open_connection`` does, which does not type its streams.
    session = _Session()
    channel, _ = await ssh.create_connection(lambda: session, host, port)
    return _GuestConnection(
        ssh,
        port,
        session,
        asyncssh.SSHReader(session, channel),
        asyncssh.SSHWriter(session, channel),
    )


class QemuGuestTcp(QemuGuestProcess):
    """Open TCP connections in guests; they are driven like process streams."""

    def __init__(self, settings: RunnerSettings) -> None:
        super().__init__(settings)
        self._stuck: dict[asyncssh.SSHClientConnection, _StuckConnections] = {}

    @override
    async def open_tcp(self, instance_id: str, host: str, port: int) -> ProcessHandle:
        """Connect to ``host:port`` from inside the guest (see the base class)."""
        if (await self._resolve_guest(instance_id)).name == WINDOWS:
            raise TcpForwardingRefusedError("Windows cannot reset connections")
        ssh = await self._get_ssh(instance_id)
        stuck = self._stuck.get(ssh)
        if stuck is not None and len(stuck.held()) >= _MAX_STUCK:
            raise TcpForwardingRefusedError("too many connections are stuck")
        try:
            connection = await asyncio.wait_for(
                open_channel(_dial(ssh, host, port)), _CONNECT_TIMEOUT
            )
        except asyncio.TimeoutError as exc:
            raise RuntimeError(f"connect to {host}:{port} timed out") from exc
        except asyncssh.ChannelOpenError as exc:
            if exc.code in _FORWARDING_REFUSED:
                raise TcpForwardingRefusedError(exc.reason) from exc
            raise RuntimeError(f"connect to {host}:{port} failed: {exc}") from exc
        return ProcessHandle(instance_id=instance_id, handle=connection)

    @override
    async def process_read(
        self, handle: ProcessHandle, stream: str = "stdout", size: int = 65536
    ) -> bytes:
        """Read raw bytes; a connection has no stderr (``b""`` on EOF)."""
        connection = handle.handle
        if not isinstance(connection, _GuestConnection):
            return await super().process_read(handle, stream, size)
        if handle.closed or stream != "stdout":
            return b""
        try:
            return await connection.reader.read(
                max(1, min(size, self.STREAM_CHUNK_SIZE))
            )
        except (asyncssh.Error, OSError):
            return b""

    @override
    async def process_write(
        self, handle: ProcessHandle, data: bytes, sequence: int | None = None
    ) -> None:
        """Send raw bytes to the process or the connection's peer."""
        connection = handle.handle
        if not isinstance(connection, _GuestConnection):
            await super().process_write(handle, data, sequence)
            return
        if handle.closed or not data:
            return
        try:
            connection.writer.write(data)
        except (asyncssh.Error, OSError) as exc:
            raise RuntimeError(f"stream write failed: {exc}") from exc

    @override
    async def process_write_eof(
        self, handle: ProcessHandle, sequence: int | None = None
    ) -> None:
        """Half-close the process stdin or the connection."""
        connection = handle.handle
        if not isinstance(connection, _GuestConnection):
            await super().process_write_eof(handle, sequence)
        elif not handle.closed:
            with contextlib.suppress(asyncssh.Error, OSError):
                connection.writer.write_eof()

    @override
    async def process_wait(self, handle: ProcessHandle) -> int | None:
        """Wait for the process tree; a connection has none and no exit code."""
        if isinstance(handle.handle, _GuestConnection):
            return None
        return await super().process_wait(handle)

    @override
    async def process_detach(self, handle: ProcessHandle) -> None:
        """Release the local side of the process or connection."""
        if isinstance(handle.handle, _GuestConnection):
            await self._close_connection(handle, handle.handle)
        else:
            await super().process_detach(handle)

    @override
    async def process_close(self, handle: ProcessHandle) -> bool | None:
        """End the process tree or the connection."""
        if not isinstance(handle.handle, _GuestConnection):
            return await super().process_close(handle)
        await self._close_connection(handle, handle.handle)
        return None

    async def _close_connection(
        self, handle: ProcessHandle, connection: _GuestConnection
    ) -> None:
        """Close a connection; one whose peer stopped reading is cut."""
        if handle.closed:
            return
        handle.closed = True
        try:
            await asyncio.wait_for(connection.finish(), _CLOSE_TIMEOUT)
        except asyncio.TimeoutError:
            logger.info("qemu_guest_connection_cut", instance_id=handle.instance_id)
        except (asyncssh.Error, OSError):
            return  # The transport is gone and took the connection with it.
        finally:
            await connection.cut()
            if not connection.session.ended:
                self._reset_later(connection)

    def _reset_later(self, connection: _GuestConnection) -> None:
        """Reset a cut connection as soon as its app answers nobody."""
        stuck = self._stuck.setdefault(connection.ssh, _StuckConnections())
        stuck.connections.append(connection)
        stuck.added.set()
        if stuck.resetting is None:
            stuck.resetting = asyncio.create_task(
                self._reset_stuck(connection.ssh, stuck), name="qemu-reset-stuck"
            )

    async def _reset_stuck(
        self, ssh: asyncssh.SSHClientConnection, stuck: _StuckConnections
    ) -> None:
        """Have the guest reset *stuck* connections until its server holds none."""
        pause = _FIRST_PAUSE
        try:
            while held := stuck.held():
                stuck.added.clear()
                command = _reset_command({connection.port for connection in held})
                try:
                    await asyncio.wait_for(
                        self._run_guest(ssh, command, check=False), _CLOSE_TIMEOUT
                    )
                except (asyncssh.Error, OSError, asyncio.TimeoutError) as exc:
                    logger.info(
                        "qemu_guest_reset_failed", error_type=type(exc).__name__
                    )
                try:
                    await asyncio.wait_for(stuck.added.wait(), pause)
                    pause = _FIRST_PAUSE
                except asyncio.TimeoutError:
                    pause = min(2 * pause, _LONGEST_PAUSE)
        finally:
            del self._stuck[ssh]
