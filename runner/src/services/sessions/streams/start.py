"""Start process and TCP streams under durable owner intents."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
import uuid

from src.runtime.agent_env import ProcessProfile
from src.runtime.base import ProcessHandle
from src.services.capture_fence import live_interaction
from src.services.workspace_helpers import sanitize_exec_workdir

from .session import (
    STREAM_CONTROL_ROOT,
    STREAM_MAX_PER_WORKSPACE,
    StreamSession,
    StreamSessions,
)
from .tcp_relay import TCP_RELAY_ARGV, validate_stream_host, validate_stream_port


class StreamStarts(StreamSessions):
    """Admit and spawn process and TCP relay streams."""

    @live_interaction
    async def stream_start_process(
        self,
        workspace_id: uuid.UUID,
        connection_id: str,
        command: list[str],
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        *,
        owner: dict[str, str] | None = None,
        process_profile: ProcessProfile | None = None,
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
        clean_env = self._sanitize_stream_env(env)
        if process_profile is not None:
            if process_profile not in ("agent", "helper"):
                raise ValueError("Invalid process profile")
            if owner is None:
                raise ValueError("Process profiles require a managed owner")
            if process_profile == "helper" and clean_env:
                raise ValueError("Helper processes require an empty environment")
        sanitize_workdir = self._sanitize_exec_workdir or sanitize_exec_workdir
        safe_workdir = sanitize_workdir(workdir or "/workspace")
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        control_path = None
        expected_token = None
        isolated_profile: ProcessProfile | None = None
        isolated_home: str | None = None
        if owner is not None:
            if (
                not isinstance(owner, dict)
                or set(owner) != {"lease_id", "epoch"}
                or not all(
                    isinstance(v, str) and 0 < len(v) <= 128 for v in owner.values()
                )
            ):
                raise ValueError("Invalid stream owner")
            if self.lease_store is None or self.intent_store is None:
                raise RuntimeError(
                    "Managed streams require durable lease and intent stores"
                )
            owner = dict(owner)
            lease = await self.lease_store.get(owner["lease_id"])
            if (
                not lease
                or lease["kind"] not in {"mcp", "computeruse", "agent"}
                or lease["epoch"] != owner["epoch"]
                or (self.epoch is not None and owner["epoch"] != self.epoch)
                or not isinstance(lease.get("expires_at"), (int, float))
                or not lease["expires_at"] > time.time()
                or not getattr(runtime, "supports_managed_process", False)
                or lease["state"] not in ("reserved", "held")
                or str(lease["workspace_id"]) != str(workspace_id)
                or lease["instance_id"] != info.instance_id
            ):
                raise ValueError("Invalid or ended stream lease")
            # Hash validated identity; never accept a caller-selected guest path.
            identity = "\0".join(
                (
                    str(workspace_id),
                    info.instance_id,
                    owner["lease_id"],
                    owner["epoch"],
                    conn_id,
                )
            )
            control_path = (
                STREAM_CONTROL_ROOT
                + "/"
                + hashlib.sha256(identity.encode()).hexdigest()
            )
            if process_profile is not None and lease["kind"] != "agent":
                raise ValueError("Process profiles require an agent lease")
            if lease["kind"] == "agent":
                isolated_profile = (
                    process_profile if process_profile is not None else "agent"
                )
                isolated_home = (
                    "/tmp/opencuria-agent-home-"
                    + hashlib.sha256(
                        f"{workspace_id}:{owner['lease_id']}:{owner['epoch']}:{conn_id}".encode()
                    ).hexdigest()[:32]
                )
        if owner is not None:
            expected_token = await runtime.probe_managed_token(info.instance_id)
            # Probe may have queued through a restart/release. Revalidate after it.
            lease = await self.lease_store.get(owner["lease_id"])
            if (
                not lease
                or lease["kind"] not in {"mcp", "computeruse", "agent"}
                or lease["state"] not in {"reserved", "held"}
                or lease["epoch"] != owner["epoch"]
                or lease["expires_at"] <= time.time()
                or str(lease["workspace_id"]) != str(workspace_id)
                or lease["instance_id"] != info.instance_id
            ):
                raise ValueError("Stream lease ended during guest probe")
        async with self._streams_guard:
            if conn_id in self._streams:
                raise ValueError(f"Duplicate connection_id: {conn_id!r}")
            if self._stream_count_for_workspace(workspace_id) >= (
                STREAM_MAX_PER_WORKSPACE
            ):
                raise ValueError("too many streams for workspace")
            if owner is not None:
                await self.intent_store.reserve(
                    {
                        "connection_id": conn_id,
                        "workspace_id": str(workspace_id),
                        "instance_id": info.instance_id,
                        "lease_id": owner["lease_id"],
                        "epoch": owner["epoch"],
                        "control_path": control_path,
                        "guest_token": expected_token,
                        "state": "starting",
                    }
                )
            reserved = StreamSession(
                connection_id=conn_id,
                workspace_id=workspace_id,
                kind="process",
                handle=None,
                runtime=runtime,
                owner=owner,
            )
            self._streams[conn_id] = reserved

        async def spawn() -> ProcessHandle:
            kwargs = (
                {"control_path": control_path, "expected_token": expected_token}
                if owner
                else {}
            )
            if isolated_profile is not None:
                kwargs["process_profile"] = isolated_profile
                kwargs["isolated_home"] = isolated_home
            handle = await runtime.spawn_process(
                info.instance_id,
                command=argv,
                workdir=safe_workdir,
                env=clean_env,
                **kwargs,
            )
            return handle

        task = asyncio.create_task(spawn())
        try:
            # Cancellation must not turn an in-flight transport into an orphan.
            handle = await asyncio.shield(task) if owner else await task
        except BaseException:
            if owner:

                async def settle() -> None:
                    try:
                        reserved.handle = await task
                    except BaseException:
                        pass
                    finally:
                        reserved.spawn_settled.set()
                    await self.stream_close(conn_id)

                asyncio.create_task(settle())
            else:
                async with self._streams_guard:
                    self._streams.pop(conn_id, None)
            raise
        reserved.handle = handle
        reserved.spawn_settled.set()
        async with self._streams_guard:
            if self._streams.get(conn_id) is reserved and not reserved.closed:
                return reserved
        await runtime.process_close(handle)
        raise ValueError(f"Duplicate connection_id: {conn_id!r}")

    @live_interaction
    async def stream_start_tcp(
        self,
        workspace_id: uuid.UUID,
        connection_id: str,
        host: str,
        port: int,
        tls: bool = False,
        server_hostname: str | None = None,
    ) -> StreamSession:
        """Open a workspace-local TCP stream via the static in-workspace relay.

        Slot reservation + spawn-outside-guard mirrors
        :meth:`stream_start_process` (see there for the race protocol).
        """
        conn_id = self._sanitize_stream_connection_id(connection_id)
        clean_host = validate_stream_host(host)
        clean_port = validate_stream_port(port)
        use_tls = bool(tls)
        sni = (server_hostname or "").strip() or clean_host
        if len(sni) > 255 or "\x00" in sni or "\n" in sni:
            raise ValueError(f"Invalid server_hostname: {server_hostname!r}")
        info = self._get_cached(workspace_id)
        runtime = self._get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        relay_argv = [
            *TCP_RELAY_ARGV,
            clean_host,
            str(clean_port),
            "1" if use_tls else "0",
            sni,
        ]
        async with self._streams_guard:
            if conn_id in self._streams:
                raise ValueError(f"Duplicate connection_id: {conn_id!r}")
            if self._stream_count_for_workspace(workspace_id) >= (
                STREAM_MAX_PER_WORKSPACE
            ):
                raise ValueError("too many streams for workspace")
            self._streams[conn_id] = StreamSession(
                connection_id=conn_id,
                workspace_id=workspace_id,
                kind="tcp",
                handle=None,
                runtime=runtime,
            )
        try:
            handle = await runtime.spawn_process(
                info.instance_id,
                command=relay_argv,
                workdir="/workspace",
                env={},
            )
        except Exception as exc:
            async with self._streams_guard:
                reserved = self._streams.get(conn_id)
                if reserved is not None and reserved.handle is None:
                    del self._streams[conn_id]
            raise RuntimeError(
                "workspace python3 relay unavailable: "
                f"{exc}. The workspace image needs python3 for TCP streams."
            ) from exc
        async with self._streams_guard:
            reserved = self._streams.get(conn_id)
            if reserved is not None and reserved.handle is None:
                reserved.handle = handle
                return reserved
        with contextlib.suppress(Exception):
            await runtime.process_close(handle)
        raise ValueError(f"Duplicate connection_id: {conn_id!r}")
