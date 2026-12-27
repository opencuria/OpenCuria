"""Managed-process stream support: the guest programs run on this host."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

from typing_extensions import override

from src.runtime.agent_env import ISOLATED_AGENT_CONFIG_ROOT
from src.runtime.base import GuestCommand, ProcessHandle
from src.runtime.broker_client import BrokerClient, BrokerConnection
from src.runtime.managed_process import ProcessLaunch, managed_argv
from src.runtime.qemu.guest_process import QemuGuestProcess, _check_started
from src.services.sessions.streams.intents import StreamIntentRow, StreamIntentStore
from src.services.sessions.streams.session import StreamSession, StreamSessions
from tests.support.guest import (
    connect_broker,
    current_token,
    run_program,
    start_process,
)
from tests.support.qemu import without_processes
from tests.support.runtime import FakeRuntime


class ManagedProcessRuntime(QemuGuestProcess, FakeRuntime):
    """The runner's managed processes in a guest that is this host, without SSH."""

    def __init__(self) -> None:
        # Everything a real runtime prepares on its host is left out.
        without_processes(self)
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
    async def workspace_exists(self, instance_id: str) -> bool:
        return True

    @override
    async def probe_managed_token(self, instance_id: str) -> dict[str, str]:
        return current_token()

    @override
    async def spawn_process(
        self, instance_id: str, launch: ProcessLaunch
    ) -> ProcessHandle:
        if self.gate:
            await self.gate.wait()
        return await super().spawn_process(instance_id, launch)

    @override
    async def _launch(self, instance_id: str, launch: ProcessLaunch) -> None:
        token = launch.expected_token or await self.probe_managed_token(instance_id)
        launch = dataclasses.replace(launch, expected_token=token)
        self.last_argv = managed_argv(launch, config_root=self.config_root)
        answer = await start_process(launch, config_root=self.config_root)
        _check_started(json.dumps(answer).encode())

    @override
    async def _connect_broker(
        self, instance_id: str, control_path: str
    ) -> BrokerConnection:
        return await connect_broker(control_path)

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        code, stdout, stderr = await run_program(command.argv)
        return code, stdout + stderr

    @override
    async def close_managed_process(self, instance_id: str, control_path: str) -> bool:
        if self.fail_close:
            raise RuntimeError("offline")
        return await super().close_managed_process(instance_id, control_path)


def client_of(handle: ProcessHandle | None) -> BrokerClient:
    """Return the broker client behind the handle of a managed process."""
    assert handle is not None
    assert isinstance(handle.handle, BrokerClient)
    return handle.handle


async def read_line(client: BrokerClient, stream: str = "stdout") -> bytes:
    """Return the next line of a process, or what came before its end."""
    line = b""
    while not line.endswith(b"\n"):
        piece = await asyncio.wait_for(client.output(stream, 1), 10)
        if not piece.data:
            break
        line += piece.data
    return line


def intents(manager: StreamSessions) -> StreamIntentStore:
    """Return the durable intent store of a manager built with a state dir."""
    assert manager.intent_store is not None
    return manager.intent_store


async def stream_row(manager: StreamSessions, connection_id: str) -> StreamIntentRow:
    """Return the persisted intent row of *connection_id* (it must exist)."""
    row = await manager.stream_record(connection_id)
    assert row is not None
    return row


async def control_path(manager: StreamSessions, connection_id: str) -> Path:
    """Return the guest control directory recorded for *connection_id*."""
    return Path((await stream_row(manager, connection_id))["control_path"])


def session_client(session: StreamSession) -> BrokerClient:
    """Return the broker client of a started process stream."""
    return client_of(session.handle)
