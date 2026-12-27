"""Harness command execution over Socket.IO (runner side, fakes only)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import RunnerSettings
from src.runtime.artifacts.spec import ArtifactDamagedError
from tests.support.harness import (
    FakeHarnessService,
    harness_interface,
    harness_payload,
    replace_attribute,
)
from tests.support.interface import make_interface


class HarnessExecWaitTests(unittest.IsolatedAsyncioTestCase):
    async def test_exec_wait_returns_separated_stdout_stderr(self) -> None:
        service = FakeHarnessService()
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        handler = interface._sio.handlers["/"]["harness:exec_wait"]
        await handler(
            harness_payload(
                workspace_id,
                "req-1",
                command=["echo", "hi"],
                workdir="/workspace",
                env={},
                timeout=10,
            )
        )
        emit.assert_awaited_with(
            "harness:exec_wait_result",
            {
                "workspace_id": str(workspace_id),
                "request_id": "req-1",
                "exit_code": 0,
                "stdout": "out",
                "stderr": "err",
            },
        )

    async def test_exec_wait_timeout_reports_error(self) -> None:
        service = FakeHarnessService()

        run = AsyncMock(side_effect=asyncio.TimeoutError)
        replace_attribute(self, service.harness, "exec_harness_command", run)
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        handler = interface._sio.handlers["/"]["harness:exec_wait"]
        await handler(
            harness_payload(
                workspace_id,
                "req-t",
                command=["sleep", "5"],
                workdir="/workspace",
                env={},
                timeout=0.02,
            )
        )
        event, payload = emit.await_args_list[-1].args
        assert event == "harness:exec_wait_result"
        assert "timed out" in payload["error"]
        assert run.await_args is not None
        assert run.await_args.args[1].timeout == 0.02


class HarnessExecWaitTrackedTests(unittest.IsolatedAsyncioTestCase):
    async def test_exec_wait_tracked_and_cancellable(self) -> None:
        service = FakeHarnessService()

        async def _slow(*args, **kwargs):
            await asyncio.sleep(5)
            raise AssertionError("the cancelled command went on")

        replace_attribute(self, service.harness, "exec_harness_command", _slow)
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        handler = interface._sio.handlers["/"]["harness:exec_wait"]
        task = asyncio.create_task(
            handler(
                harness_payload(
                    workspace_id,
                    "req-w",
                    command=["sleep", "5"],
                    workdir="/workspace",
                    env={},
                    timeout=30,
                )
            )
        )
        await asyncio.sleep(0.05)
        assert list(interface._requests.running()) == ["req-w"]
        cancel = interface._sio.handlers["/"]["harness:cancel"]
        await cancel({"request_id": "req-w"})
        await task
        assert interface._requests.running() == {}
        emit.assert_not_awaited()
        service.harness.cancel_command.assert_awaited_once_with("req-w")


_WS = "8f14e45f-ceea-4e7e-8f9b-3a1d2f0c4b5e"


@pytest.mark.parametrize(
    ("event", "payload", "reply", "fields", "field"),
    [
        (
            "harness:exec_wait",
            {"command": 5},
            "harness:exec_wait_result",
            {},
            "command",
        ),
        (
            "harness:process_start",
            {"process_id": "p1", "command": "run", "exit_path": "/x"},
            "harness:process_start_result",
            {"process_id": "p1"},
            "log_path",
        ),
        (
            "harness:process_list",
            {"process_id": 5},
            "harness:process_list_result",
            {"processes": []},
            "process_id",
        ),
        (
            "harness:process_get",
            {"process_id": ["p1"]},
            "harness:process_get_result",
            {"process_id": ""},
            "process_id",
        ),
        (
            "harness:process_stop",
            {"process_id": None},
            "harness:process_stop_result",
            {"process_id": "", "stopped": False},
            "process_id",
        ),
        (
            "harness:process_verify",
            {"expected": "all"},
            "harness:process_verify_result",
            {"processes": []},
            "expected",
        ),
        (
            "workspace:artifact_ensure",
            {"artifact_id": "computer-use"},
            "workspace:artifact_ensure_result",
            {"ok": False},
            "version",
        ),
    ],
)
async def test_off_contract_requests_get_their_correlated_error(
    event, payload, reply, fields, field
) -> None:
    service = FakeHarnessService()
    interface, emit = harness_interface(service)

    await interface._sio.handlers["/"][event](
        {"workspace_id": _WS, "request_id": "r1", **payload}
    )

    emit.assert_awaited_once()
    assert emit.await_args is not None
    sent, answer = emit.await_args.args
    error = answer.pop("error")
    assert (sent, answer) == (
        reply,
        {"workspace_id": _WS, "request_id": "r1", **fields},
    )
    assert field in error
    assert service.exec_calls == []
    assert interface._requests.running() == {}


async def test_an_off_contract_cancel_is_dropped() -> None:
    interface, emit = harness_interface(FakeHarnessService())
    await interface._sio.handlers["/"]["harness:cancel"]({"request_id": 7})
    emit.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_damaged_runtime_reply_carries_its_code_but_no_guest_output():
    ensure = AsyncMock(side_effect=ArtifactDamagedError)
    service = SimpleNamespace(
        runtime_artifacts=SimpleNamespace(ensure_runtime_artifact=ensure)
    )
    interface = make_interface(service, RunnerSettings(state_dir=tempfile.mkdtemp()))
    interface._sio.emit = AsyncMock()
    handler = interface._sio.handlers["/"]["workspace:artifact_ensure"]
    workspace_id = str(uuid.uuid4())

    await handler(
        {
            "workspace_id": workspace_id,
            "request_id": "damaged-1",
            "artifact_id": "claude-agent",
            "version": "2.1.354",
        }
    )

    interface._sio.emit.assert_awaited_once_with(
        "workspace:artifact_ensure_result",
        {
            "workspace_id": workspace_id,
            "request_id": "damaged-1",
            "ok": False,
            "error": "Installed runtime is damaged and could not be replaced",
            "code": "runtime_damaged",
        },
    )
