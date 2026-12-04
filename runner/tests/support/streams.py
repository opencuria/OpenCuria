"""Managed-process stream support: guest scripts run as local subprocesses."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

from typing_extensions import override

from src.runtime.agent_env import (
    ISOLATED_AGENT_CONFIG_ROOT,
    isolated_agent_env_preamble,
)
from src.runtime.base import ProcessHandle
from src.runtime.managed_process import ProcessLaunch, managed_argv, managed_close_argv
from src.services.sessions.streams.intents import StreamIntentStore
from src.services.sessions.streams.session import StreamSession, StreamSessions
from tests.support.runtime import FakeRuntime


def current_token() -> dict[str, str]:
    """Return this host's boot identity as the guest token probe would."""
    return {
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "init_starttime": Path("/proc/1/stat")
        .read_text()
        .rsplit(")", 1)[1]
        .split()[19],
    }


class ManagedProcessRuntime(FakeRuntime):
    """Run the managed-process guest scripts as local subprocesses."""

    def __init__(self) -> None:
        self.managed = True
        self.fail_close = False
        self.gate: asyncio.Event | None = None
        self.last_argv: list[str] | None = None
        self.config_root = ISOLATED_AGENT_CONFIG_ROOT

    @property
    @override
    def supports_managed_process(self) -> bool:
        return self.managed

    @override
    async def probe_managed_token(self, instance_id: str) -> dict[str, str]:
        return current_token()

    @override
    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        if self.gate:
            await self.gate.wait()
        launch = dataclasses.replace(
            launch, expected_token=launch.expected_token or current_token()
        )
        argv = managed_argv(launch, config_root=self.config_root)
        self.last_argv = argv
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if launch.process_profile is not None:
            assert process.stdin is not None
            process.stdin.write(
                isolated_agent_env_preamble(
                    launch.env,
                    config_root=self.config_root,
                    process_profile=launch.process_profile,
                )
            )
            await process.stdin.drain()
        return ProcessHandle(
            instance_id, process, {"control_path": launch.control_path}
        )

    @override
    async def close_managed_process(self, instance_id: str, control_path: str) -> bool:
        if self.fail_close:
            raise RuntimeError("offline")
        proc = await asyncio.create_subprocess_exec(
            *managed_close_argv(control_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, error = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(error.decode() or "unverified")
        return True

    @override
    async def process_close(self, handle: ProcessHandle) -> bool | None:
        control_path = handle.metadata["control_path"]
        assert isinstance(control_path, str)
        await self.close_managed_process(handle.instance_id, control_path)
        await asyncio.wait_for(local_process(handle).wait(), 10)
        return True


def local_process(handle: ProcessHandle) -> asyncio.subprocess.Process:
    """Return the local subprocess behind a handle of a local test runtime."""
    process = handle.handle
    assert isinstance(process, asyncio.subprocess.Process)
    return process


def session_process(session: StreamSession) -> asyncio.subprocess.Process:
    """Return the local subprocess of a started process stream."""
    assert session.handle is not None
    return local_process(session.handle)


def intents(manager: StreamSessions) -> StreamIntentStore:
    """Return the durable intent store of a manager built with a state dir."""
    assert manager.intent_store is not None
    return manager.intent_store


async def stream_row(
    manager: StreamSessions, connection_id: str
) -> dict[str, str | None]:
    """Return the persisted intent row of *connection_id* (it must exist).

    Every column is text; only ``guest_token`` may be NULL.
    """
    row = await manager.stream_record(connection_id)
    assert row is not None
    return row


async def control_path(manager: StreamSessions, connection_id: str) -> Path:
    """Return the guest control directory recorded for *connection_id*."""
    path = (await stream_row(manager, connection_id))["control_path"]
    assert path is not None
    return Path(path)
