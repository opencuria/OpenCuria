"""Harness command execution over Socket.IO (runner side, fakes only)."""

from __future__ import annotations

import asyncio
import unittest
import uuid

from tests.support.harness import (
    FakeHarnessService,
    harness_interface,
    harness_payload,
    replace_attribute,
)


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

        async def _slow(*args, **kwargs):
            await asyncio.sleep(5)
            return (0, "", "")  # pragma: no cover -- cancelled while sleeping

        replace_attribute(self, service.harness, "exec_harness_command", _slow)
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


class HarnessExecWaitTrackedTests(unittest.IsolatedAsyncioTestCase):
    async def test_exec_wait_tracked_and_cancellable(self) -> None:
        service = FakeHarnessService()

        async def _slow(*args, **kwargs):
            await asyncio.sleep(5)
            return (0, "", "")  # pragma: no cover -- cancelled while sleeping

        replace_attribute(self, service.harness, "exec_harness_command", _slow)
        interface, _ = harness_interface(service)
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
        assert "harness:req-w" in interface._running_tasks
        cancel = interface._sio.handlers["/"]["harness:cancel"]
        await cancel({"request_id": "req-w"})
        await task
        await asyncio.sleep(0)
        assert "harness:req-w" not in interface._running_tasks
