"""Workspace file events: harness reads, chunked writes, listings, finds, editor."""

from __future__ import annotations

import base64
import unittest
import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
import structlog.testing

from tests.support.harness import (
    FakeHarnessService,
    harness_interface,
    harness_payload,
)
from tests.support.logs import rendered_logs


class HarnessFileHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_list_ok(self) -> None:
        service = FakeHarnessService()
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()

        await interface._sio.handlers["/"]["harness:read_file"](
            harness_payload(workspace_id, "r1", path="/workspace/a.txt")
        )
        await interface._sio.handlers["/"]["harness:list"](
            harness_payload(workspace_id, "l1", path="/workspace")
        )

        emitted = {call.args[0]: call.args[1] for call in emit.await_args_list}
        assert emitted["harness:read_file_result"]["mime_type"] == "text/plain"
        assert emitted["harness:list_result"]["entries"][0]["name"] == "a.txt"

    async def test_harness_file_rpcs_allow_external_paths(self) -> None:
        service = FakeHarnessService()
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        handlers = interface._sio.handlers["/"]
        path = "/etc/runner-test.txt"

        await handlers["harness:read_file"](
            harness_payload(workspace_id, "r-external", path=path)
        )
        await handlers["harness:list"](
            harness_payload(workspace_id, "l-external", path="/etc")
        )

        emitted = {call.args[0]: call.args[1] for call in emit.await_args_list}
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
        interface, emit = harness_interface(service)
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

        event, payload = emit.await_args_list[-1].args
        assert event == "harness:write_file_result"
        assert payload["ok"]
        assert service.write_calls == [
            (workspace_id, path, base64.b64encode(b"first second").decode(), 416)
        ]
        assert service.file_access_calls == [("write", path, True)]
        await handlers["harness:write_file_finish"](
            harness_payload(workspace_id, "w-chunked-external", path=path)
        )
        assert emit.await_args_list[-1].args[1]["error"] == "unknown write transfer"

    async def test_file_explorer_rejects_external_paths_by_default(self) -> None:
        service = FakeHarnessService()
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        handlers = interface._sio.handlers["/"]

        await handlers["files:list"](
            harness_payload(workspace_id, "l-external", path="/etc")
        )

        emitted = {call.args[0]: call.args[1] for call in emit.await_args_list}
        assert emitted["files:list_result"]["entries"] == []
        assert "Path must be under /workspace" in emitted["files:list_result"]["error"]
        assert service.file_access_calls == [("list", "/etc", False)]

    async def test_files_find_emits_capped_paths(self) -> None:
        service = FakeHarnessService()
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        await interface._sio.handlers["/"]["files:find"](
            harness_payload(workspace_id, "f1", query="a.txt", limit=50)
        )
        event, payload = emit.await_args_list[-1].args
        assert event == "files:find_result"
        assert payload["paths"][0]["path"] == "/workspace/a.txt"
        assert not payload["truncated"]
        assert service.find_calls[0][1] == "a.txt"

    async def test_files_find_invalid_query_reports_error(self) -> None:
        service = FakeHarnessService()
        interface, emit = harness_interface(service)
        workspace_id = uuid.uuid4()
        await interface._sio.handlers["/"]["files:find"](
            harness_payload(workspace_id, "f-evil", query="..")
        )
        event, payload = emit.await_args_list[-1].args
        assert event == "files:find_result"
        assert payload["paths"] == []
        assert "Invalid find query" in payload["error"]


WORKSPACE = uuid.UUID(int=61)


def _rig() -> tuple[FakeHarnessService, AsyncMock, dict[str, Any]]:
    service = FakeHarnessService()
    interface, emit = harness_interface(service)
    return service, emit, interface._sio.handlers["/"]


def _results(emit: AsyncMock, event: str) -> list[dict[str, Any]]:
    return [call.args[1] for call in emit.await_args_list if call.args[0] == event]


async def test_a_read_answers_service_defaults_and_passes_the_size_cap() -> None:
    service, emit, handlers = _rig()
    service._read_file_impl = AsyncMock(return_value={"content": "aGk="})
    await handlers["harness:read_file"](
        harness_payload(WORKSPACE, "r1", path="/workspace/a", max_size=10)
    )
    service._read_file_impl.assert_awaited_once_with(
        WORKSPACE, "/workspace/a", max_size=10, allow_external=True
    )
    [result] = _results(emit, "harness:read_file_result")
    assert result == {
        "workspace_id": str(WORKSPACE),
        "request_id": "r1",
        "path": "/workspace/a",
        "size": 0,
        "truncated": False,
        "mime_type": "",
        "content": "aGk=",
    }


async def test_a_failed_read_echoes_what_it_can_and_logs_an_error() -> None:
    service, emit, handlers = _rig()
    service._read_file_impl = AsyncMock(side_effect=PermissionError("denied"))
    with structlog.testing.capture_logs() as logs:
        await handlers["harness:read_file"](
            {"workspace_id": 7, "request_id": ["r"], "path": None}
        )
        await handlers["harness:read_file"](
            harness_payload(WORKSPACE, "r2", path="/workspace/a")
        )
    malformed, denied = _results(emit, "harness:read_file_result")
    assert (malformed["workspace_id"], malformed["request_id"], malformed["path"]) == (
        "",
        "",
        "/workspace",
    )
    assert "workspace_id" in malformed["error"]
    assert denied["error"] == "denied"
    # Off the contract: refused on arrival; a failed read: logged as an error.
    assert [e["log_level"] for e in logs] == ["warning", "error"]


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"request_id": ""}, "request_id must not be empty"),
        ({"mode": "rwx"}, "mode"),
        ({"mode": 0o1000}, "Invalid file mode: 512"),
        ({"mode": -1}, "Invalid file mode: -1"),
        ({"path": "/workspace/a\x00b"}, "Invalid path"),
        ({"total_chunks": -1}, "invalid total_chunks"),
        ({"workspace_id": "nope"}, "badly formed"),
    ],
)
async def test_a_write_start_is_refused_with_an_answer(fields, message) -> None:
    service, emit, handlers = _rig()
    payload = {
        **harness_payload(WORKSPACE, "w1", path="/workspace/a", total_chunks=1),
        **fields,
    }
    await handlers["harness:write_file_start"](payload)
    [result] = _results(emit, "harness:write_file_result")
    assert message in result["error"]
    assert result["request_id"] == payload["request_id"]
    await handlers["harness:write_file_finish"](
        harness_payload(WORKSPACE, "w1", path="/workspace/a", total_chunks=1)
    )
    assert service.write_calls == []


async def _upload(handlers: dict[str, Any], request_id: str, **start: object) -> None:
    await handlers["harness:write_file_start"](
        harness_payload(
            WORKSPACE, request_id, path="/workspace/a", total_chunks=1, **start
        )
    )


@pytest.mark.parametrize(("mode", "expected"), [(None, 0o644), (0o600, 0o600)])
async def test_a_write_keeps_its_mode(mode, expected) -> None:
    service, emit, handlers = _rig()
    await _upload(handlers, "w1", **({} if mode is None else {"mode": mode}))
    await handlers["harness:write_file_chunk"](
        harness_payload(
            WORKSPACE,
            "w1",
            path="/workspace/a",
            index=0,
            total_chunks=1,
            content="aGk=",
        )
    )
    await handlers["harness:write_file_finish"](
        harness_payload(WORKSPACE, "w1", path="/workspace/a", total_chunks=1)
    )
    assert service.write_calls == [(WORKSPACE, "/workspace/a", "aGk=", expected)]
    assert _results(emit, "harness:write_file_result") == [
        {
            "workspace_id": str(WORKSPACE),
            "request_id": "w1",
            "path": "/workspace/a",
            "ok": True,
        }
    ]


async def test_chunks_and_finishes_without_a_request_id_are_dropped() -> None:
    _, emit, handlers = _rig()
    chunk = {"path": "/workspace/a", "index": 0, "total_chunks": 1, "content": "aGk="}
    blank = harness_payload(WORKSPACE, "", path="/workspace/a")
    with structlog.testing.capture_logs() as logs:
        await handlers["harness:write_file_chunk"]({"workspace_id": str(WORKSPACE)})
        await handlers["harness:write_file_finish"]({"workspace_id": str(WORKSPACE)})
        await handlers["harness:write_file_chunk"]({**blank, **chunk})
        await handlers["harness:write_file_finish"](blank)
    emit.assert_not_awaited()
    assert [e["event"] for e in logs] == [
        "realtime_payload_off_contract",
        "realtime_payload_off_contract",
        "harness_write_file_chunk_missing_request_id",
        "harness_write_file_finish_missing_request_id",
    ]


@pytest.mark.parametrize(
    ("event", "reply"),
    [
        ("harness:write_file_start", "harness:write_file_result"),
        ("harness:list", "harness:list_result"),
        ("files:list", "files:list_result"),
    ],
)
async def test_off_contract_file_requests_answer_their_request(event, reply) -> None:
    service, emit, handlers = _rig()
    await handlers[event](harness_payload(WORKSPACE, "q1", path=["/workspace"]))
    [answer] = _results(emit, reply)
    assert (answer["workspace_id"], answer["request_id"]) == (str(WORKSPACE), "q1")
    assert "path" in answer["error"]
    assert answer.get("entries", []) == []
    assert service.write_calls == []


async def test_a_failed_chunk_aborts_the_upload() -> None:
    service, emit, handlers = _rig()
    await _upload(handlers, "w1")
    await handlers["harness:write_file_chunk"](
        harness_payload(
            WORKSPACE, "w1", path="/workspace/a", index=5, total_chunks=1, content="x"
        )
    )
    await handlers["harness:write_file_finish"](
        harness_payload(WORKSPACE, "w1", path="/workspace/a", total_chunks=1)
    )
    chunk_error, finish_error = _results(emit, "harness:write_file_result")
    assert chunk_error["error"]
    assert finish_error["error"] == "unknown write transfer"
    assert service.write_calls == []


async def test_a_failed_write_answers_and_forgets_the_upload() -> None:
    service, emit, handlers = _rig()
    service._write_file_content_impl = AsyncMock(side_effect=OSError("disk full"))
    await _upload(handlers, "w1")
    await handlers["harness:write_file_chunk"](
        harness_payload(
            WORKSPACE,
            "w1",
            path="/workspace/a",
            index=0,
            total_chunks=1,
            content="aGk=",
        )
    )
    finish = harness_payload(WORKSPACE, "w1", path="/workspace/a", total_chunks=1)
    await handlers["harness:write_file_finish"](finish)
    await handlers["harness:write_file_finish"](finish)
    failed, unknown = _results(emit, "harness:write_file_result")
    assert failed["error"] == "disk full"
    assert unknown["error"] == "unknown write transfer"


async def test_a_harness_listing_maps_entries_and_reports_failures() -> None:
    service, emit, handlers = _rig()
    service._list_files_impl = AsyncMock(
        return_value=[
            {"name": "src", "path": "/workspace/src", "type": "directory", "size": 64},
            {"name": "link", "type": "symlink"},
        ]
    )
    await handlers["harness:list"](harness_payload(WORKSPACE, "l1", path="/workspace"))
    service._list_files_impl.side_effect = OSError("gone")
    await handlers["harness:list"](harness_payload(WORKSPACE, "l2", path="/x"))
    listed, failed = _results(emit, "harness:list_result")
    assert listed["path"] == "/workspace"
    assert listed["entries"] == [
        {"name": "src", "path": "/workspace/src", "is_dir": True, "size": 64},
        {"name": "link", "path": "", "is_dir": False, "size": 0},
    ]
    assert failed == {
        "workspace_id": str(WORKSPACE),
        "request_id": "l2",
        "path": "/x",
        "entries": [],
        "error": "gone",
    }


async def test_an_explorer_listing_is_held_to_the_contract() -> None:
    service, emit, handlers = _rig()
    entry = {"name": "a", "path": "/workspace/a", "type": "file", "size": 1}
    service._list_files_impl = AsyncMock(return_value=[{**entry, "inode": 9}])
    await handlers["files:list"](harness_payload(WORKSPACE, "l1"))
    [result] = _results(emit, "files:list_result")
    assert result["entries"] == [entry]
    assert "error" not in result


async def test_a_find_answers_defaults_and_echoes_only_text_queries() -> None:
    service, emit, handlers = _rig()
    service._find_files_impl = AsyncMock(return_value={})
    await handlers["files:find"](harness_payload(WORKSPACE, "f1", query="main"))
    service._find_files_impl.assert_awaited_once_with(WORKSPACE, query="main", limit=50)
    service._find_files_impl.side_effect = ValueError("Invalid find query")
    await handlers["files:find"](harness_payload(WORKSPACE, "f2", query="ma\x00in"))
    await handlers["files:find"](harness_payload(WORKSPACE, "f3", query=["main"]))
    found, failed, refused = _results(emit, "files:find_result")
    assert (found["paths"], found["truncated"], found["query"]) == ([], False, "main")
    assert (failed["query"], failed["paths"], failed["error"]) == (
        "ma\x00in",
        [],
        "Invalid find query",
    )
    # Off the contract (a list): refused on arrival, the query echoed as "".
    assert (refused["query"], refused["paths"]) == ("", [])
    assert "query" in refused["error"]


async def test_editor_reads_and_writes_answer_their_acknowledgement() -> None:
    service, _, handlers = _rig()
    read, save = service.read_editor, service.save_editor
    read.return_value = {"ok": True, "content": "x", "revision": "r1"}
    save.return_value = {"ok": True, "revision": "r2"}
    assert await handlers["files:editor_read"](
        {"workspace_id": str(WORKSPACE), "path": "/workspace/a"}
    ) == {"ok": True, "content": "x", "revision": "r1"}
    assert await handlers["files:editor_write"](
        {
            "workspace_id": str(WORKSPACE),
            "path": "/workspace/a",
            "content": "y",
            "expected_revision": "r1",
        }
    ) == {"ok": True, "revision": "r2"}
    read.assert_awaited_once_with(WORKSPACE, "/workspace/a")
    save.assert_awaited_once_with(WORKSPACE, "/workspace/a", "y", "r1")


async def test_failed_editor_calls_answer_a_coded_failure() -> None:
    service, _, handlers = _rig()
    service.read_editor.side_effect = OSError("unreadable")
    save = service.save_editor
    with structlog.testing.capture_logs() as logs:
        read = await handlers["files:editor_read"](
            {"workspace_id": str(WORKSPACE), "path": "/workspace/a"}
        )
        written = await handlers["files:editor_write"](
            {
                "workspace_id": "nope",
                "path": "/workspace/a",
                "content": "y",
                "expected_revision": None,
            }
        )
        refused = await handlers["files:editor_write"]({"workspace_id": "nope"})
    # PY-runner-1: editor RPC failures are logged, not only answered.
    assert [(e["event"], e["log_level"]) for e in logs] == [
        ("files_editor_read_failed", "error"),
        ("files_editor_write_failed", "error"),
        ("realtime_payload_off_contract", "warning"),
    ]
    assert read == {"ok": False, "code": "file_read_failed", "message": "unreadable"}
    assert written == {
        "ok": False,
        "code": "file_write_failed",
        "message": "badly formed hexadecimal UUID string",
    }
    assert refused["ok"] is False
    assert refused["code"] == "file_write_failed"
    assert "content" in refused["message"]
    save.assert_not_awaited()


async def test_an_off_contract_editor_read_never_logs_the_file_content() -> None:
    service, _, handlers = _rig()
    secret = "SECRET-FILE-CONTENT-41f2"
    # An answer off the contract: the validation error quotes the offending
    # value, here the file content.
    service.read_editor.return_value = {"ok": secret}
    with rendered_logs() as output:
        read = await handlers["files:editor_read"](
            {"workspace_id": str(WORKSPACE), "path": "/workspace/a"}
        )

    assert read["ok"] is False
    assert read["code"] == "file_read_failed"
    assert secret not in str(read)
    assert "files_editor_read_failed" in output.getvalue()
    assert secret not in output.getvalue()
