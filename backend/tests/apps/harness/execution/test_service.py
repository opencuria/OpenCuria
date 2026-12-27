"""The harness service of a process: always a facade that submits commands."""

from __future__ import annotations

import inspect
import uuid
from unittest.mock import AsyncMock

import pytest

from apps.harness.execution import service as process
from apps.harness.execution.commands import RemoteHarnessService
from apps.harness.services import HarnessService
from apps.runners.services.composition import RunnerService


@pytest.fixture(autouse=True)
def _fresh_process(monkeypatch):
    monkeypatch.setattr(process, "_process", process._ProcessService())


def test_api_processes_get_one_remote_facade():
    facade = process.get_harness_service()
    assert isinstance(facade, RemoteHarnessService)
    assert process.get_harness_service() is facade


def test_the_execution_process_submits_commands_too():
    """Another worker may own the run an agent's tool or a due task means."""
    live = HarnessService()
    facade = process.configure_execution_service(live)
    assert isinstance(facade, RemoteHarnessService)
    assert process.get_harness_service() is facade
    assert facade._reads is live
    with pytest.raises(RuntimeError, match="already configured"):
        process.configure_execution_service(HarnessService())


def test_a_facade_already_in_use_cannot_be_replaced():
    facade = process.get_harness_service()
    assert isinstance(facade, RemoteHarnessService)
    assert not facade._reads.run_registry.records
    with pytest.raises(RuntimeError, match="already configured"):
        process.configure_execution_service(HarnessService())


async def test_the_live_service_stops_session_processes_through_the_runners(
    monkeypatch,
):
    runners = RunnerService(sio_server=AsyncMock())
    stop = AsyncMock()
    monkeypatch.setattr(runners.process_manager, "stop_session_processes", stop)
    monkeypatch.setattr(process, "get_runner_service", lambda: runners)
    live = process.create_default_harness_service()
    workspace_id, session_id = uuid.uuid4(), uuid.uuid4()
    assert live.process_cleanup is not None
    assert live.accessor_factory is not None
    for reason in ("", "aborted"):
        pending = live.process_cleanup(workspace_id, session_id, reason=reason)
        assert inspect.isawaitable(pending)
        await pending
    assert [call.kwargs["reason"] for call in stop.await_args_list] == [
        "run_finished",
        "aborted",
    ]
    stop.assert_awaited_with(workspace_id, session_id, reason="aborted")
