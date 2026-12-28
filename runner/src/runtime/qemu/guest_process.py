"""Managed processes and terminals inside guests, held by their brokers.

The guest's launcher starts a process together with its broker, which then
serves it over a Unix socket. Connections to the socket are channels of the
shared SSH transport and need no guest process. The process outlives them, the
transport and this runner; :class:`~src.runtime.broker_client.BrokerClient`
connects again on its own.

Windows guests are always connected by a relay process: their native SSH server
cannot reach the sockets of MSYS2. Brokers do survive its sessions, although it
ends every session's job: MSYS2 starts programs outside the job it runs in.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import functools
import json
import weakref
from collections.abc import Coroutine

import asyncssh
import structlog
from asyncssh.stream import SSHUNIXStreamSession
from typing_extensions import override

from src.config import RunnerSettings
from src.runtime.base import (
    GuestLifecycleChangedError,
    ProcessHandle,
    PtyHandle,
    PtyLaunch,
)
from src.runtime.broker_client import WRITE_SIZE, BrokerClient, BrokerConnection
from src.runtime.guest_relay import CONNECTED
from src.runtime.json_values import is_dict
from src.runtime.managed_process import (
    OutputPositions,
    ProcessExistsError,
    ProcessGoneError,
    ProcessLaunch,
    ProcessOutput,
    ProcessState,
    TerminalSize,
    broker_socket,
    managed_argv,
    managed_input,
    relay_argv,
)
from src.runtime.stream_wrapper import shell_quote_argv

from .guest_exec import GuestProcess, QemuGuestExec
from .guest_os import WINDOWS
from .ssh import OutputMark, open_channel

logger = structlog.get_logger(__name__)

#: Seconds a guest gets to start a process, and to open one connection.
_START_TIMEOUT = 30.0
_CONNECT_TIMEOUT = 15.0
#: Seconds a broker gets to end its process before a guest command does it.
_TERMINATE_TIMEOUT = 10.0
#: The same for terminals, whose close must not keep anybody waiting.
_HANG_UP_TIMEOUT = 4.0
#: Longest wait for input to be taken, below the 15 s the backend waits for the
#: acknowledgement of a write: a process that pauses reading keeps its stream.
_INPUT_TIMEOUT = 5.0
_READ_SIZE = 64 * 1024
#: Longest reason of a guest that is shown to people.
_REASON_LIMIT = 200


class _Connection:
    """A connection to a broker as a channel of the guest's SSH transport."""

    def __init__(
        self,
        reader: asyncssh.SSHReader[bytes],
        writer: asyncssh.SSHWriter[bytes],
    ) -> None:
        self._reader = reader
        self._writer = writer

    def write(self, data: bytes) -> None:
        """Send bytes."""
        try:
            self._writer.write(data)
        except asyncssh.Error as exc:
            raise ConnectionError(str(exc)) from exc

    async def read(self) -> bytes:
        """Return received bytes, none once the connection is over."""
        try:
            return await self._reader.read(_READ_SIZE)
        except asyncssh.Error as exc:
            raise ConnectionError(str(exc)) from exc

    def close(self) -> None:
        """Close the channel and drop what is not sent."""
        self._writer.channel.abort()


async def _open_socket(ssh: asyncssh.SSHClientConnection, path: str) -> _Connection:
    """Let the guest's SSH server connect to one of its Unix sockets."""
    # As asyncssh's ``open_unix_connection`` does, which does not type its streams.
    session = SSHUNIXStreamSession[bytes]()
    channel, _ = await ssh.create_unix_connection(lambda: session, path)
    return _Connection(
        asyncssh.SSHReader(session, channel), asyncssh.SSHWriter(session, channel)
    )


def _broker(handle: ProcessHandle | PtyHandle) -> BrokerClient:
    """Return the broker client behind a handle of a managed process."""
    if not isinstance(handle.handle, BrokerClient):
        raise TypeError("The handle does not belong to a managed process")
    return handle.handle


def _control_path(handle: ProcessHandle) -> str:
    return str(handle.metadata["control_path"])


async def _read_line(output: asyncssh.SSHReader[bytes], mark: OutputMark) -> bytes:
    """Return the first line a guest program prints."""
    await mark.skip_to(output)
    return await output.readline()


def _check_started(answer: bytes) -> None:
    """Raise what the guest's launcher refused a start for."""
    try:
        reply: object = json.loads(answer)
    except ValueError:
        reply = None
    if not is_dict(reply):
        raise RuntimeError("The guest could not start the process")
    if reply.get("ok") is True:
        return
    code = str(reply.get("code"))
    if code == "exists":
        raise ProcessExistsError("The process was already started")
    if code == "closed":
        raise ProcessGoneError(ProcessState("closed"))
    if code == "token":
        raise GuestLifecycleChangedError("The guest restarted before the start")
    if code == "config":
        raise RuntimeError("The guest refused the launch")
    reason = str(reply.get("reason") or "unknown reason")[:_REASON_LIMIT]
    raise RuntimeError(f"The guest could not start the process ({reason})")


class QemuGuestProcess(QemuGuestExec):
    """Start managed processes and terminals and stay attached to them."""

    def __init__(self, settings: RunnerSettings) -> None:
        super().__init__(settings)
        #: The attached client of each managed process, by guest and directory.
        self._brokers: weakref.WeakValueDictionary[tuple[str, str], BrokerClient] = (
            weakref.WeakValueDictionary()
        )
        #: Guest tokens by transport: a guest cannot restart behind one.
        self._tokens: weakref.WeakKeyDictionary[
            asyncssh.SSHClientConnection, dict[str, str]
        ] = weakref.WeakKeyDictionary()

    # --- Start and attach ---------------------------------------------------------

    @property
    @override
    def supports_managed_process(self) -> bool:
        """Support durable guest stream supervision and fenced recovery."""
        return True

    @override
    async def probe_managed_token(self, instance_id: str) -> dict[str, str]:
        """Read the guest's incarnation, once per transport."""
        ssh = await self._get_ssh(instance_id)
        token = self._tokens.get(ssh)
        if token is None:
            token = await super().probe_managed_token(instance_id)
            self._tokens[ssh] = token
        return dict(token)

    @override
    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        """Start a process; one with a control path is held by a broker."""
        control_path = launch.control_path
        if not control_path:
            return await super().spawn_process(instance_id, launch)
        if not launch.command or any("\x00" in part for part in launch.command):
            raise ValueError("command must be a non-empty argv without NUL bytes")
        await self._launch(instance_id, launch)
        client = await self._attach(instance_id, control_path)
        return self._process_handle(instance_id, control_path, client)

    @override
    async def attach_process(
        self,
        instance_id: str,
        control_path: str,
        positions: OutputPositions | None = None,
    ) -> ProcessHandle:
        """Attach to a managed process that was started before."""
        client = await self._attach(instance_id, control_path, positions)
        return self._process_handle(instance_id, control_path, client)

    @staticmethod
    def _process_handle(
        instance_id: str, control_path: str, client: BrokerClient
    ) -> ProcessHandle:
        return ProcessHandle(instance_id, client, {"control_path": control_path})

    async def _launch(self, instance_id: str, launch: ProcessLaunch) -> None:
        """Have the guest start a process and its broker."""
        if launch.expected_token is None:
            token = await self.probe_managed_token(instance_id)
            launch = dataclasses.replace(launch, expected_token=token)
        document = managed_input(launch)
        mark = OutputMark()
        command = await self._guest_command(
            instance_id, mark.before(f"exec {shell_quote_argv(managed_argv(launch))}")
        )
        ssh = await self._get_ssh(instance_id)
        process: GuestProcess = await open_channel(
            ssh.create_process(command, encoding=None)
        )
        try:
            process.stdin.write(document)
            process.stdin.write_eof()
            answer = await asyncio.wait_for(
                _read_line(process.stdout, mark), _START_TIMEOUT
            )
        finally:
            process.close()
        _check_started(answer)
        logger.info(
            "qemu_managed_process_started",
            instance_id=instance_id,
            control_path=launch.control_path,
            kind=launch.kind,
            # argv[0] only: arguments may embed secret-adjacent material.
            command=launch.command[0],
        )

    async def _attach(
        self,
        instance_id: str,
        control_path: str,
        positions: OutputPositions | None = None,
        *,
        terminal: bool = False,
    ) -> BrokerClient:
        client = BrokerClient(
            functools.partial(self._connect_broker, instance_id, control_path),
            positions,
            terminal=terminal,
            label=control_path,
        )
        await client.attach()
        self._brokers[instance_id, control_path] = client
        return client

    # --- Connections --------------------------------------------------------------

    async def _connect_broker(
        self, instance_id: str, control_path: str
    ) -> BrokerConnection:
        """Connect to a broker, or tell why nobody will ever answer there."""
        try:
            return await asyncio.wait_for(
                self._dial_broker(instance_id, control_path), _CONNECT_TIMEOUT
            )
        except ProcessGoneError:
            raise
        except GuestLifecycleChangedError as exc:
            raise ProcessGoneError(ProcessState("gone")) from exc
        except (asyncssh.Error, OSError, RuntimeError, asyncio.TimeoutError) as exc:
            if await self._is_guest_off(instance_id):
                raise ProcessGoneError(ProcessState("gone")) from exc
            raise ConnectionError("The guest is not reachable") from exc

    async def _is_guest_off(self, instance_id: str) -> bool:
        """Whether the hypervisor proves that nothing runs in the guest."""
        try:
            status = await self.get_workspace_status(instance_id)
        except Exception:
            logger.debug("guest_status_unknown", exc_info=True)
            return False
        return status.is_off

    async def _dial_broker(self, instance_id: str, control_path: str) -> _Connection:
        ssh = await self._get_ssh(instance_id)
        if (await self._resolve_guest(instance_id)).name != WINDOWS:
            try:
                return await open_channel(
                    _open_socket(ssh, broker_socket(control_path))
                )
            except asyncssh.ChannelOpenError as exc:
                logger.debug(
                    "broker_socket_not_opened", process=control_path, reason=exc.reason
                )
            # That proves nothing: the server may open no sockets at all, or the
            # transport was lost. The broker of an ended process still has its
            # result, so only a program that finds nobody there tells it is gone.
        connection = await self._open_relay(ssh, instance_id, control_path)
        if connection is None:
            await self._require_running(instance_id, control_path)
            raise ConnectionError("The broker does not answer")
        return connection

    async def _require_running(self, instance_id: str, control_path: str) -> None:
        state = await self.process_state(instance_id, control_path)
        if state.status != "running":
            raise ProcessGoneError(state)

    async def _open_relay(
        self, ssh: asyncssh.SSHClientConnection, instance_id: str, control_path: str
    ) -> _Connection | None:
        """Connect with a process in the guest; None if nobody listens."""
        mark = OutputMark()
        command = await self._guest_command(
            instance_id,
            mark.before(f"exec {shell_quote_argv(relay_argv(control_path))}"),
        )
        process: GuestProcess = await open_channel(
            ssh.create_process(command, encoding=None)
        )
        try:
            await mark.skip_to(process.stdout)
            connected = await process.stdout.read(len(CONNECTED)) == CONNECTED
        except BaseException:
            process.close()
            raise
        if not connected:
            process.close()
            return None
        return _Connection(process.stdout, process.stdin)

    # --- Processes ----------------------------------------------------------------

    @override
    async def process_output(
        self, handle: ProcessHandle, stream: str = "stdout", size: int = 65536
    ) -> ProcessOutput:
        """Read from a managed process, with the bytes' position."""
        size = max(1, min(size, self.STREAM_CHUNK_SIZE))
        return await _broker(handle).output(stream, size)

    @override
    def process_ack(self, handle: ProcessHandle, stream: str, position: int) -> None:
        """Let the guest forget output before *position*."""
        _broker(handle).acknowledge(stream, position)

    @override
    async def process_read(
        self, handle: ProcessHandle, stream: str = "stdout", size: int = 65536
    ) -> bytes:
        """Read raw bytes; what was read counts as confirmed."""
        if not isinstance(handle.handle, BrokerClient):
            return await super().process_read(handle, stream, size)
        if handle.closed:
            return b""
        output = await self.process_output(handle, stream, size)
        self.process_ack(handle, stream, output.position + len(output.data))
        return output.data

    @override
    async def process_write(
        self, handle: ProcessHandle, data: bytes, sequence: int | None = None
    ) -> None:
        """Write raw bytes to the process stdin."""
        if not isinstance(handle.handle, BrokerClient):
            await super().process_write(handle, data, sequence)
        elif sequence is not None:
            await self._write(handle.handle.write(data, sequence))
        elif data and not handle.closed:
            for start in range(0, len(data), WRITE_SIZE):
                piece = bytes(data[start : start + WRITE_SIZE])
                writing = self._write(handle.handle.write(piece))
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(writing, _INPUT_TIMEOUT)

    @staticmethod
    async def _write(writing: Coroutine[object, object, None]) -> None:
        try:
            await writing
        except (ProcessGoneError, BufferError) as exc:
            raise RuntimeError(f"stream write failed: {exc}") from exc

    @override
    async def process_write_eof(
        self, handle: ProcessHandle, sequence: int | None = None
    ) -> None:
        """Half-close the process stdin (graceful EOF)."""
        if not isinstance(handle.handle, BrokerClient):
            await super().process_write_eof(handle, sequence)
        elif sequence is not None:
            await self._write(handle.handle.write_eof(sequence))
        elif not handle.closed:
            with contextlib.suppress(ProcessGoneError):
                await handle.handle.write_eof()

    @override
    async def process_wait(self, handle: ProcessHandle) -> int | None:
        """Wait for the process tree to exit; None if the result is unknown."""
        if not isinstance(handle.handle, BrokerClient):
            return await super().process_wait(handle)
        return await handle.handle.wait()

    @override
    async def process_detach(self, handle: ProcessHandle) -> None:
        """Leave a managed process running in the guest."""
        if not isinstance(handle.handle, BrokerClient):
            await super().process_detach(handle)
            return
        handle.closed = True
        await handle.handle.detach()

    @override
    async def process_release(self, handle: ProcessHandle) -> None:
        """Let the guest forget an ended managed process and its output."""
        handle.closed = True
        await _broker(handle).release(forget=True)

    @override
    async def process_close(self, handle: ProcessHandle) -> bool | None:
        """End the process and everything it started; True: that is proven."""
        if not isinstance(handle.handle, BrokerClient):
            return await super().process_close(handle)
        closed = await self.close_managed_process(
            handle.instance_id, _control_path(handle)
        )
        await self.process_detach(handle)
        return closed

    @override
    async def close_managed_process(self, instance_id: str, control_path: str) -> bool:
        """End a managed process, by its attached broker or a guest command."""
        client = self._brokers.get((instance_id, control_path))
        if client is not None and await self._terminate(client, _TERMINATE_TIMEOUT):
            return True
        return await super().close_managed_process(instance_id, control_path)

    @staticmethod
    async def _terminate(
        client: BrokerClient, timeout: float, *, forget: bool = False
    ) -> bool:
        """Have the broker end its process; whether that is proven.

        A broker that does not manage it in time is left: a close by the guest's
        launcher has to end both.
        """
        try:
            await asyncio.wait_for(client.terminate(forget=forget), timeout)
        except ProcessGoneError:
            return False
        except asyncio.TimeoutError:
            await client.detach()
            return False
        return True

    # --- Terminals ----------------------------------------------------------------

    @override
    async def exec_pty(self, instance_id: str, launch: PtyLaunch) -> PtyHandle:
        """Open a terminal that its broker holds."""
        process = ProcessLaunch(
            command=launch.command or ["/bin/bash", "-l"],
            workdir=launch.workdir or "/workspace",
            env=launch.env,
            control_path=launch.control_path,
            expected_token=launch.expected_token,
            kind="terminal",
            size=TerminalSize(launch.cols, launch.rows),
        )
        await self._launch(instance_id, process)
        return await self.attach_pty(instance_id, launch.control_path)

    @override
    async def attach_pty(
        self, instance_id: str, control_path: str, position: int | None = None
    ) -> PtyHandle:
        """Attach to a terminal that was opened before."""
        client = await self._attach(
            instance_id, control_path, OutputPositions(stdout=position), terminal=True
        )
        return PtyHandle(instance_id, client, client.position("stdout"))

    @override
    async def pty_output(self, handle: PtyHandle, size: int = 4096) -> ProcessOutput:
        """Wait for output of the terminal."""
        return await _broker(handle).output("stdout", max(1, size))

    @override
    async def pty_write(self, handle: PtyHandle, data: bytes) -> None:
        """Send data to the terminal's program."""
        client = _broker(handle)
        for start in range(0, len(data), WRITE_SIZE):
            await self._write(client.write(bytes(data[start : start + WRITE_SIZE])))

    @override
    async def pty_resize(self, handle: PtyHandle, cols: int, rows: int) -> None:
        """Resize the terminal."""
        _broker(handle).resize(cols, rows)

    @override
    async def pty_detach(self, handle: PtyHandle) -> None:
        """Leave the terminal running in the guest."""
        await _broker(handle).detach()

    @override
    async def pty_close(self, handle: PtyHandle) -> bool:
        """Hang up the terminal; whether its end is proven."""
        client = _broker(handle)
        closed = await self._terminate(client, _HANG_UP_TIMEOUT, forget=True)
        await self.pty_detach(handle)
        return closed
