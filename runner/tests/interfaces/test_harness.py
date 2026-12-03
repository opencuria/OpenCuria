"""Tests for harness workspace-access handlers (runner side, fakes only)."""

from __future__ import annotations

import asyncio
import base64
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
        interface = harness_interface(service)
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
        interface._sio.emit.assert_awaited_with(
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
        interface = harness_interface(service)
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
        event, payload = interface._sio.emit.await_args.args
        assert event == "harness:exec_wait_result"
        assert "timed out" in payload["error"]


class HarnessFileHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_list_ok(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()

        await interface._sio.handlers["/"]["harness:read_file"](
            harness_payload(workspace_id, "r1", path="/workspace/a.txt")
        )
        await interface._sio.handlers["/"]["harness:list"](
            harness_payload(workspace_id, "l1", path="/workspace")
        )

        emitted = {
            call.args[0]: call.args[1] for call in interface._sio.emit.await_args_list
        }
        assert emitted["harness:read_file_result"]["mime_type"] == "text/plain"
        assert emitted["harness:list_result"]["entries"][0]["name"] == "a.txt"

    async def test_harness_file_rpcs_allow_external_paths(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        handlers = interface._sio.handlers["/"]
        path = "/etc/runner-test.txt"

        await handlers["harness:read_file"](
            harness_payload(workspace_id, "r-external", path=path)
        )
        await handlers["harness:list"](
            harness_payload(workspace_id, "l-external", path="/etc")
        )

        emitted = {
            call.args[0]: call.args[1] for call in interface._sio.emit.await_args_list
        }
        assert (
            emitted["harness:read_file_result"]["content"]
            == base64.b64encode(b"hi").decode()
        )
        assert emitted["harness:list_result"]["entries"][0]["name"] == "a.txt"
        assert service.file_access_calls == [
            ("read", path, True),
            ("list", "/etc", True),
        ]

    async def test_harness_chunked_write_allows_external_path(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        handlers = interface._sio.handlers["/"]
        path = "/etc/chunked.txt"
        encoded_content = base64.b64encode(b"first second").decode()
        chunks = [encoded_content[:8], encoded_content[8:]]

        await handlers["harness:write_file_start"](
            harness_payload(
                workspace_id,
                "w-chunked-external",
                path=path,
                total_chunks=len(chunks),
                mode=0o640,
            )
        )
        # Send out of order to verify the transfer reassembles by chunk index.
        for index in reversed(range(len(chunks))):
            await handlers["harness:write_file_chunk"](
                harness_payload(
                    workspace_id,
                    "w-chunked-external",
                    path=path,
                    index=index,
                    total_chunks=len(chunks),
                    content=chunks[index],
                )
            )
        await handlers["harness:write_file_finish"](
            harness_payload(
                workspace_id,
                "w-chunked-external",
                path=path,
                total_chunks=len(chunks),
            )
        )

        event, payload = interface._sio.emit.await_args.args
        assert event == "harness:write_file_result"
        assert payload["ok"]
        assert service.write_calls == [
            (workspace_id, path, base64.b64encode(b"first second").decode(), 416)
        ]
        assert service.file_access_calls == [("write", path, True)]
        await handlers["harness:write_file_finish"](
            harness_payload(workspace_id, "w-chunked-external", path=path)
        )
        assert (
            interface._sio.emit.await_args.args[1]["error"] == "unknown write transfer"
        )

    async def test_file_explorer_rejects_external_paths_by_default(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        handlers = interface._sio.handlers["/"]

        await handlers["files:list"](
            harness_payload(workspace_id, "l-external", path="/etc")
        )

        emitted = {
            call.args[0]: call.args[1] for call in interface._sio.emit.await_args_list
        }
        assert emitted["files:list_result"]["entries"] == []
        assert "Path must be under /workspace" in emitted["files:list_result"]["error"]
        assert service.file_access_calls == [("list", "/etc", False)]

    async def test_files_find_emits_capped_paths(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        await interface._sio.handlers["/"]["files:find"](
            harness_payload(workspace_id, "f1", query="a.txt", limit=50)
        )
        event, payload = interface._sio.emit.await_args.args
        assert event == "files:find_result"
        assert payload["paths"][0]["path"] == "/workspace/a.txt"
        assert not payload["truncated"]
        assert service.find_calls[0][1] == "a.txt"

    async def test_files_find_invalid_query_reports_error(self) -> None:
        service = FakeHarnessService()
        interface = harness_interface(service)
        workspace_id = uuid.uuid4()
        await interface._sio.handlers["/"]["files:find"](
            harness_payload(workspace_id, "f-evil", query="..")
        )
        event, payload = interface._sio.emit.await_args.args
        assert event == "files:find_result"
        assert payload["paths"] == []
        assert "Invalid find query" in payload["error"]


class HarnessExecWaitTrackedTests(unittest.IsolatedAsyncioTestCase):
    async def test_exec_wait_tracked_and_cancellable(self) -> None:
        service = FakeHarnessService()

        async def _slow(*args, **kwargs):
            await asyncio.sleep(5)
            return (0, "", "")  # pragma: no cover -- cancelled while sleeping

        replace_attribute(self, service.harness, "exec_harness_command", _slow)
        interface = harness_interface(service)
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
