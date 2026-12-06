import asyncio
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock

import aiohttp
import pytest
import socketio

from src.config import RunnerSettings
from tests.support.interface import FakeWorkspaceService, make_interface


class WebSocketReconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_loop_survives_handshake_timeouts(self) -> None:
        """A hanging backend must not kill the reconnect loop (and the runner)."""
        interface = make_interface(
            FakeWorkspaceService(), RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        sio = interface._sio
        sio.reconnection_delay = sio.reconnection_delay_max = 0.01
        sio.randomization_factor = 0
        attempts = 0

        async def failing_connect(*args, **kwargs) -> None:
            nonlocal attempts
            attempts += 1
            if attempts < 3:
                # aiohttp's handshake timeout, raised when the backend
                # accepts TCP but never answers (e.g. during a restart).
                raise asyncio.TimeoutError()
            # The reconnect loop creates its abort event before connecting.
            assert sio._reconnect_abort is not None
            sio._reconnect_abort.set()
            raise aiohttp.ClientConnectionError("refused")

        sio.eio.connect = failing_connect
        await asyncio.wait_for(sio._handle_reconnect(), 5)

        assert attempts == 3


@pytest.mark.asyncio
async def test_observation_leaves_credential_evidence_to_the_service(
    tmp_path: Path,
) -> None:
    """The transport refreshes credential presence via the service, then reports."""
    service = FakeWorkspaceService()
    order: list[str] = []
    heartbeat = asyncio.Event()

    async def statuses() -> list[dict[str, object]]:
        order.append("heartbeat")
        heartbeat.set()
        return []

    service.refresh_credential_presence.side_effect = lambda: order.append(
        "credentials"
    )
    service.registry.get_workspace_heartbeat_statuses.side_effect = statuses
    interface = make_interface(
        service,
        RunnerSettings(state_dir=str(tmp_path), inventory_interval=10**12),
    )
    observation = asyncio.create_task(interface._observation_loop())
    try:
        await asyncio.wait_for(heartbeat.wait(), timeout=2)
        assert order[:2] == ["credentials", "heartbeat"]
    finally:
        observation.cancel()
        await asyncio.gather(observation, return_exceptions=True)
        interface._operations.journal.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        "deleted",
        "already_absent",
        RuntimeError("blocked"),
    ],
)
async def test_image_deletion_uses_runtime_reference(
    tmp_path: Path, outcome: str | Exception
) -> None:
    """Image deletion has no workspace dependency and retains durable results."""
    service = FakeWorkspaceService()
    delete = service.images.delete_image_reference
    delete.side_effect = outcome if isinstance(outcome, Exception) else None
    delete.return_value = outcome
    interface = make_interface(service, RunnerSettings(state_dir=str(tmp_path)))
    interface._operations.emit = AsyncMock()
    try:
        await interface._sio.handlers["/"]["task:delete_image_instance"](
            {
                "task_id": "delete",
                "operation_id": "delete",
                "attempt": 1,
                "runner_id": "runner",
                "target": "image",
                "image_instance_id": "image",
                "image_ref": "physical-reference",
            }
        )
        delete.assert_awaited_once_with(image_ref="physical-reference")
        event, result = interface._operations.journal.pending()[0]
        assert result["execution_finished"]
        if isinstance(outcome, Exception):
            assert event == "image_instance:delete_failed"
            assert result["outcome_known"]
        else:
            assert event == "image_instance:deleted"
            assert result["image_instance_id"] == "image"
            assert result["already_absent"] == (outcome == "already_absent")
    finally:
        interface._operations.journal.close()


class WebSocketCloneWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_clone_failure_emits_workspace_id(self) -> None:
        service = FakeWorkspaceService()
        service.images.create_workspace_from_image_instance = AsyncMock(
            side_effect=RuntimeError("boom")
        )

        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._operations.emit = AsyncMock()

        task_id = "clone-task-1"
        workspace_id = uuid.uuid4()
        payload: dict[str, object] = {
            "task_id": task_id,
            "workspace_id": str(workspace_id),
            "image_ref": str(uuid.uuid4()),
            "agent_type": "copilot",
            "env_vars": {},
            "ssh_keys": [],
        }

        handler = interface._sio.handlers["/"][
            "task:create_workspace_from_image_instance"
        ]
        payload.update(
            operation_id=task_id,
            attempt=1,
            target=str(workspace_id),
            runner_id="runner",
        )
        await handler(payload)

        packet = interface._operations.emit.await_args_list[-1].args
        assert packet[0] == "operation:result"
        assert packet[1]["event"] == "workspace:error"
        assert packet[1]["data"]["workspace_id"] == str(workspace_id)
        assert "preserved" in packet[1]["data"]["error"]
        assert not packet[1]["data"]["outcome_known"]


class WebSocketCredentialInjectTests(unittest.IsolatedAsyncioTestCase):
    async def test_inject_credentials_acks_presence_and_emits_event(self) -> None:
        service = FakeWorkspaceService()
        interface = make_interface(
            service, RunnerSettings(state_dir=tempfile.mkdtemp())
        )
        interface._operations.emit = AsyncMock()
        task_id = "inject-task-1"
        workspace_id = uuid.uuid4()

        handler = interface._sio.handlers["/"]["task:inject_credentials"]
        result = await handler(
            {
                "task_id": task_id,
                "operation_id": task_id,
                "target": str(workspace_id),
                "attempt": 1,
                "runner_id": "runner",
                "workspace_id": str(workspace_id),
                "env_vars": {"GITHUB_TOKEN": "secret"},
                "files": [],
                "ssh_keys": [],
            }
        )

        assert result == {"ok": True, "credentials_present": True}
        emitted = interface._operations.emit.await_args_list[-1]
        assert emitted.args[0] == "operation:result"
        assert emitted.args[1]["event"] == "workspace:credentials_injected"
        assert emitted.args[1]["data"]["credentials_present"]


@pytest.mark.asyncio
async def test_start_retries_initial_backend_outage_without_leaving_runner(tmp_path):
    interface = make_interface(
        FakeWorkspaceService(), RunnerSettings(state_dir=str(tmp_path))
    )
    interface._sio.connect = AsyncMock(
        side_effect=[socketio.exceptions.ConnectionError("backend offline"), None]
    )
    interface._stopping.wait = AsyncMock(side_effect=asyncio.TimeoutError)

    async def connected_wait():
        interface._stopping.set()

    interface._sio.wait = AsyncMock(side_effect=connected_wait)
    try:
        await interface.start()
        assert interface._sio.connect.await_count == 2
        interface._sio.wait.assert_awaited_once()
    finally:
        interface._operations.journal.close()


@pytest.mark.asyncio
async def test_stop_wakes_startup_backoff_without_waiting_for_backend(tmp_path):
    interface = make_interface(
        FakeWorkspaceService(), RunnerSettings(state_dir=str(tmp_path))
    )
    interface._sio.connect = AsyncMock(
        side_effect=socketio.exceptions.ConnectionError("backend offline")
    )
    attempted = asyncio.Event()
    wait = interface._stopping.wait

    async def waiting_to_retry():
        attempted.set()
        return await wait()

    interface._stopping.wait = waiting_to_retry
    task = asyncio.create_task(interface.start())
    try:
        await asyncio.wait_for(attempted.wait(), 2)
        await interface.stop()
        await asyncio.wait_for(task, 2)
        interface._sio.connect.assert_awaited_once()
    finally:
        interface._operations.journal.close()
