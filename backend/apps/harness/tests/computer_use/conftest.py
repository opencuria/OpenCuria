"""Fixtures for Computer Use and desktop tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from apps.harness.computer_use.desktop import AgentDesktop


@pytest.fixture
async def desktop_workspace(tmp_path, monkeypatch):
    # Exercise the actual RPC implementation without starting a VM or X server.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[5] / "runner"))
    from src.models import DesktopSession
    from src.services.sessions.desktop.lease_store import DesktopLeaseStore
    from src.services.sessions.desktop.manager import DesktopManager

    workspace = uuid4()
    store = DesktopLeaseStore(tmp_path)
    running = False
    runtime = SimpleNamespace(
        get_workspace_status=AsyncMock(
            return_value=SimpleNamespace(instance_id="guest", status="running")
        )
    )
    manager = DesktopManager(
        get_cached=lambda _: SimpleNamespace(instance_id="guest"),
        get_runtime=lambda _: runtime,
        lease_store=store,
        epoch="epoch",
        close_owner_streams=AsyncMock(return_value=True),
    )

    async def start(*args, **kwargs):
        nonlocal running
        running = True
        manager._desktop_sessions.setdefault(
            workspace, DesktopSession(workspace, "guest")
        )

    async def stop(*args, **kwargs):
        nonlocal running
        running = False
        manager._desktop_sessions.pop(workspace, None)

    manager._ensure_desktop_process_locked = AsyncMock(side_effect=start)
    manager._stop_desktop_process = AsyncMock(side_effect=stop)
    manager._verify_binding = AsyncMock()
    manager._is_desktop_session_live = AsyncMock(side_effect=lambda _: running)

    class Accessor:
        workspace_id = str(workspace)

        async def desktop_action(self, action, args=None):
            return await manager.desktop_action(workspace, action, args)

    agents = []

    async def agent():
        desktop = AgentDesktop(Accessor(), str(uuid4()))
        agents.append(desktop)
        await desktop.prepare()
        return desktop

    yield SimpleNamespace(
        manager=manager,
        store=store,
        workspace=workspace,
        accessor=Accessor(),
        agent=agent,
    )
    for desktop in agents:
        await desktop.aclose()
