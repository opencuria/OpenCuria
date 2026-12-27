"""Start process and TCP streams under durable owner intents."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import TypedDict

import structlog
from typing_extensions import Unpack

from src.runtime.agent_env import ProcessProfile
from src.runtime.base import (
    ProcessHandle,
    RuntimeBackend,
    TcpForwardingRefusedError,
)
from src.runtime.fencing import live_interaction
from src.runtime.managed_process import ProcessExistsError, ProcessLaunch
from src.services.workspace_helpers import sanitize_exec_workdir

from .admission import (
    StreamBinding,
    lease_admits,
    lease_live,
    process_profile,
    stream_owner,
)
from .session import StreamEndedError, StreamSession, StreamSessions
from .tcp_relay import (
    TCP_RELAY_ARGV,
    needs_dns,
    validate_stream_host,
    validate_stream_port,
)

logger = structlog.get_logger(__name__)


class ProcessStreamOptions(TypedDict, total=False):
    """Optional fields of a process stream request; each is validated here."""

    #: Working directory in the guest; absent or None: "/workspace".
    workdir: str | None
    #: Explicit environment (validated); absent: none (least privilege).
    env: object
    #: Managed-process owner token; absent: an unmanaged stream.
    owner: object
    #: Isolation profile name; absent: none.
    process_profile: object


class TcpStreamOptions(TypedDict, total=False):
    """TLS options of a TCP stream request."""

    #: Wrap the connection in TLS; absent: False.
    tls: bool
    #: TLS server name; absent or None: the target host.
    server_hostname: str | None


@dataclass(frozen=True)
class _ManagedLaunch:
    """An admitted managed stream: its binding and the guest it launches in."""

    binding: StreamBinding
    expected_token: dict[str, str]
    profile: ProcessProfile | None
    home: str | None


def _launch(
    argv: list[str], workdir: str, env: dict[str, str], managed: _ManagedLaunch | None
) -> ProcessLaunch:
    """Describe the process to spawn, fenced and isolated when managed."""
    if managed is None:
        return ProcessLaunch(command=argv, workdir=workdir, env=env)
    return ProcessLaunch(
        command=argv,
        workdir=workdir,
        env=env,
        control_path=managed.binding.control_path,
        expected_token=managed.expected_token,
        process_profile=managed.profile,
        isolated_home=managed.home,
    )


async def _spawn(
    runtime: RuntimeBackend, instance_id: str, launch: ProcessLaunch
) -> ProcessHandle:
    """Start the process, or attach if an earlier attempt started it."""
    try:
        return await runtime.spawn_process(instance_id, launch)
    except ProcessExistsError:
        return await runtime.attach_process(instance_id, str(launch.control_path))


def _relay_argv(
    host: str, port: int, *, tls: bool = False, server_hostname: str | None = None
) -> list[str]:
    """Return the relay argv for one TCP target; TLS names the host by default."""
    sni = (server_hostname or "").strip() or host
    if len(sni) > 255 or "\x00" in sni or "\n" in sni:
        raise ValueError(f"Invalid server_hostname: {server_hostname!r}")
    return [*TCP_RELAY_ARGV, host, str(port), "1" if tls else "0", sni]


class StreamStarts(StreamSessions):
    """Admit and spawn process and TCP relay streams."""

    async def stream_resume(
        self, workspace_id: uuid.UUID, connection_id: str, owner: object
    ) -> StreamSession | None:
        """Return the stream that an earlier start with this id made, if any.

        It may be over: then its end was, or will be, reported.

        Raises:
            ValueError: The id belongs to another stream or a closed one.
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        session = self._streams.get(conn_id)
        if session is None or session.closed:
            session = self._ended.get(conn_id) or await self._recorded_end(conn_id)
        if session is None:
            return None
        expected = None if owner is None else stream_owner(owner)
        if (session.workspace_id, session.owner) != (workspace_id, expected):
            raise ValueError(f"Duplicate connection_id: {conn_id!r}")
        if session.closed:
            return session
        await session.spawn_settled.wait()
        return self._streams.get(conn_id)

    async def _recorded_end(self, connection_id: str) -> StreamSession | None:
        """Return a managed stream that ended; None if a start is still due."""
        row = await self.stream_record(connection_id)
        if row is None:
            return None
        if row["end"] is None:
            if row["state"] == "starting":
                return None
            raise StreamEndedError(f"Stream was closed: {connection_id!r}")
        workspace_id = uuid.UUID(row["workspace_id"])
        return StreamSession(
            connection_id=connection_id,
            workspace_id=workspace_id,
            kind="process",
            handle=None,
            runtime=self._bound_runtime(workspace_id),
            owner={"lease_id": row["lease_id"], "epoch": row["epoch"]},
            closed=True,
        )

    @live_interaction
    async def stream_start_process(
        self,
        workspace_id: uuid.UUID,
        connection_id: str,
        command: object,
        **options: Unpack[ProcessStreamOptions],
    ) -> StreamSession:
        """Spawn a workspace-bound stdio process stream (least-privilege env).

        The slot (id + per-workspace limit) is reserved under the guard,
        but the slow ``spawn_process`` runs *outside* the guard so one
        slow spawn never head-of-line-blocks other stream operations.
        A spawn failure rolls the reservation back; a close racing the
        spawn releases the just-spawned process instead of leaking it.
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        argv = self._sanitize_stream_command(command)
        env = self._sanitize_stream_env(options.get("env"))
        owner = options.get("owner")
        profile = process_profile(
            options.get("process_profile"), managed=owner is not None, env=env
        )
        workdir = sanitize_exec_workdir(options.get("workdir") or "/workspace")
        info, runtime = self._targets.running(workspace_id)
        managed = None
        if owner is not None:
            binding = StreamBinding(
                workspace_id, info.instance_id, conn_id, stream_owner(owner)
            )
            managed = await self._admit(binding, runtime, profile)
        reserved = await self._reserve(
            StreamSession(
                connection_id=conn_id,
                workspace_id=workspace_id,
                kind="process",
                handle=None,
                runtime=runtime,
                owner=managed.binding.owner if managed else None,
            ),
            managed,
        )
        launch = _launch(argv, workdir, env, managed)
        return await self._spawn_reserved(
            reserved, info.instance_id, launch, managed=managed is not None
        )

    async def _admit(
        self,
        binding: StreamBinding,
        runtime: RuntimeBackend,
        profile: ProcessProfile | None,
    ) -> _ManagedLaunch:
        """Admit a managed stream under its live owner lease, or raise.

        The guest token probe may queue through a restart or release, so the
        lease is checked again after it.
        """
        leases = self.lease_store
        if leases is None or self.intent_store is None:
            raise RuntimeError(
                "Managed streams require durable lease and intent stores"
            )
        lease = await leases.get(binding.owner["lease_id"])
        if not (
            lease_admits(lease, binding, self.epoch)
            and runtime.supports_managed_process
        ):
            raise ValueError("Invalid or ended stream lease")
        isolated = lease["kind"] == "agent"
        if profile is not None and not isolated:
            raise ValueError("Process profiles require an agent lease")
        token = await runtime.probe_managed_token(binding.instance_id)
        if not lease_live(await leases.get(binding.owner["lease_id"]), binding):
            raise ValueError("Stream lease ended during guest probe")
        if not isolated:
            return _ManagedLaunch(binding, token, None, None)
        return _ManagedLaunch(binding, token, profile or "agent", binding.isolated_home)

    async def _reserve(
        self, session: StreamSession, managed: _ManagedLaunch | None
    ) -> StreamSession:
        """Reserve the connection id and a workspace slot for *session*.

        A managed stream commits its durable intent first, so no guest-side
        launch effect can precede it.
        """
        conn_id = session.connection_id
        async with self._streams_guard:
            if conn_id in self._streams:
                raise ValueError(f"Duplicate connection_id: {conn_id!r}")
            self._require_capacity(session.workspace_id, direct=session.direct)
            if managed is not None:
                await self._intents().reserve(
                    managed.binding.intent(), managed.expected_token
                )
            self._streams[conn_id] = session
        return session

    async def _spawn_reserved(
        self,
        reserved: StreamSession,
        instance_id: str,
        launch: ProcessLaunch,
        *,
        managed: bool,
    ) -> StreamSession:
        """Spawn the reserved process; hand it out unless a close won the race."""
        conn_id = reserved.connection_id
        runtime = reserved.runtime
        spawn = asyncio.create_task(_spawn(runtime, instance_id, launch))
        try:
            # Cancellation must not turn an in-flight transport into an orphan.
            handle = await asyncio.shield(spawn) if managed else await spawn
        except BaseException:
            if not managed:
                reserved.spawn_settled.set()
                await self._forget([reserved])
            elif not self._detached:
                self._track(self._settle_abandoned_spawn(reserved, spawn))
            raise
        reserved.handle = handle
        reserved.spawn_settled.set()
        async with self._streams_guard:
            if self._streams.get(conn_id) is reserved and not reserved.closed:
                return reserved
        await runtime.process_close(handle)
        raise ValueError(f"Duplicate connection_id: {conn_id!r}")

    async def _settle_abandoned_spawn(
        self, reserved: StreamSession, spawn: asyncio.Task[ProcessHandle]
    ) -> None:
        """Let a managed spawn whose caller went away settle, then close it."""
        try:
            reserved.handle = await spawn
        except (Exception, asyncio.CancelledError):
            # Any outcome settles the reservation; the close proves the end.
            logger.warning(
                "managed_stream_spawn_abandoned",
                connection_id=reserved.connection_id,
                exc_info=True,
            )
        finally:
            reserved.spawn_settled.set()
        await self.stream_close(reserved.connection_id)

    @live_interaction
    async def stream_start_tcp(
        self,
        workspace_id: uuid.UUID,
        connection_id: str,
        host: str,
        port: object,
        **options: Unpack[TcpStreamOptions],
    ) -> StreamSession:
        """Open a TCP connection from inside the workspace.

        The guest's SSH server connects; the static in-workspace relay program
        does for TLS, in guests whose server forwards no connections, and to
        names: the server would look them up while everything else on the
        guest's SSH transport waits.
        Slot reservation + spawn-outside-guard mirrors
        :meth:`stream_start_process` (see there for the race protocol).
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        target = (validate_stream_host(host), validate_stream_port(port))
        relay_argv = _relay_argv(*target, **options)
        info, runtime = self._targets.running(workspace_id)
        reserved = await self._reserve(
            StreamSession(
                connection_id=conn_id,
                workspace_id=workspace_id,
                kind="tcp",
                handle=None,
                runtime=runtime,
                direct=not options.get("tls", False) and not needs_dns(target[0]),
            ),
            None,
        )
        try:
            handle = await self._connect(reserved, info.instance_id, target, relay_argv)
            reserved.handle = handle
        except BaseException:
            await self._forget([reserved])
            raise
        finally:
            reserved.spawn_settled.set()
        async with self._streams_guard:
            if self._streams.get(conn_id) is reserved:
                return reserved
        try:
            await runtime.process_close(handle)
        except Exception:
            logger.warning(
                "stream_relay_close_failed", connection_id=conn_id, exc_info=True
            )
        raise ValueError(f"Duplicate connection_id: {conn_id!r}")

    async def _connect(
        self,
        reserved: StreamSession,
        instance_id: str,
        target: tuple[str, int],
        relay_argv: list[str],
    ) -> ProcessHandle:
        """Connect to *target* directly if the guest allows it, else by relay."""
        if reserved.direct:
            try:
                return await reserved.runtime.open_tcp(instance_id, *target)
            except TcpForwardingRefusedError:
                async with self._streams_guard:
                    self._require_capacity(reserved.workspace_id, direct=False)
                    reserved.direct = False
        try:
            return await reserved.runtime.spawn_process(
                instance_id,
                ProcessLaunch(command=relay_argv, workdir="/workspace", env={}),
            )
        except Exception as exc:
            raise RuntimeError(
                "workspace python3 relay unavailable: "
                f"{exc}. The workspace image needs python3 for TCP streams."
            ) from exc
