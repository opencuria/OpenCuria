"""Tests for the editor and file-listing relay of the runner services."""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from structlog.testing import capture_logs

from apps.runners.exceptions import WorkspaceNotFoundError
from apps.runners.models.workspaces import Workspace
from apps.runners.services.composition import RunnerService
from apps.runners.services.domains.file_transfer import FileTransferService

pytestmark = pytest.mark.django_db(transaction=True)


def _chunk(**overrides: object) -> dict[str, object]:
    return {
        "workspace_id": str(uuid.uuid4()),
        "request_id": "read-1",
        "path": "/workspace/a.txt",
        "index": 0,
        "total_chunks": 1,
        "content": "QUJD",
        **overrides,
    }


def test_harness_read_chunks_are_bounded():
    """Chunks carry at most 256 KiB of clean base64 and 1..560 slices."""

    def valid(**overrides) -> bool:
        return FileTransferService.validate_runner_file_chunk(
            "harness:read_file_chunk", _chunk(**overrides)
        )

    exact = "A" * (256 * 1024)
    assert valid(content=exact)
    assert valid(content=" \n".join([exact]))
    for invalid in (
        {"content": exact + "AAAA"},
        {"content": ""},
        {"total_chunks": 561},
        {"index": 1},
        {"total_chunks": True},
        {"path": ""},
    ):
        assert not valid(**invalid)
    assert FileTransferService.validate_runner_file_chunk("files:list_result", {})


@pytest.mark.parametrize(
    "counter",
    [
        {"index": float("inf")},
        {"total_chunks": float("inf")},
        {"index": float("nan")},
        {"total_chunks": "1e400"},
        {"index": "zero"},
        {"index": None},
        {"index": [0]},
    ],
)
def test_chunk_counters_that_are_no_integers_are_refused(counter) -> None:
    """Regression (BE-4 cf40c5a0c): inf used to escape as OverflowError."""
    assert not FileTransferService.validate_runner_file_chunk(
        "harness:read_file_chunk", _chunk(**counter)
    )


@pytest.mark.parametrize("counter", [{"index": "0"}, {"total_chunks": 2.0}])
def test_numeric_text_and_float_counters_are_read_as_integers(counter) -> None:
    """The runner's counters are converted, as before the change."""
    assert FileTransferService.validate_runner_file_chunk(
        "harness:read_file_chunk", _chunk(**counter)
    )


@pytest.mark.parametrize("data", [None, "chunk", ["chunk"]])
def test_chunks_that_are_not_objects_are_refused(data: object) -> None:
    """A chunk payload is a JSON object."""
    assert not FileTransferService.validate_runner_file_chunk(
        "harness:read_file_chunk", data
    )


@pytest.fixture
def editor(service: RunnerService, monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """The runner call of editor operations, answering a revision."""
    call = AsyncMock(return_value={"ok": True, "revision": "r2"})
    monkeypatch.setattr(service.runner_transport, "call_runner", call)
    monkeypatch.setattr(
        service.workspace_lifecycle, "touch_workspace_activity", AsyncMock()
    )
    return call


async def test_editor_reads_relay_the_path_and_record_activity(
    service: RunnerService, editor: AsyncMock, workspace: Workspace
) -> None:
    """A read sends only the path; the workspace counts as active."""
    result = await service.file_transfer.editor_file_operation(
        workspace.id, "read", {"path": "/workspace/a.py", "content": "ignored"}
    )

    assert result == {"ok": True, "revision": "r2"}
    [call] = editor.await_args_list
    assert str(call.args[1]) == "files:editor_read"
    assert call.args[2] == {
        "workspace_id": str(workspace.id),
        "path": "/workspace/a.py",
    }
    assert call.kwargs == {"ack_timeout": 60}
    touch = service.workspace_lifecycle.touch_workspace_activity
    assert isinstance(touch, AsyncMock)
    touch.assert_awaited_once_with(workspace.id)


async def test_editor_writes_carry_the_expected_revision(
    service: RunnerService, editor: AsyncMock, workspace: Workspace
) -> None:
    """Saves are revision-checked by the runner."""
    await service.file_transfer.editor_file_operation(
        workspace.id,
        "write",
        {"path": "/workspace/a.py", "content": "x = 1\n", "expected_revision": "r1"},
    )

    [call] = editor.await_args_list
    assert str(call.args[1]) == "files:editor_write"
    assert call.args[2] == {
        "workspace_id": str(workspace.id),
        "path": "/workspace/a.py",
        "content": "x = 1\n",
        "expected_revision": "r1",
    }


async def test_unknown_editor_operations_and_workspaces_fail(
    service: RunnerService, editor: AsyncMock
) -> None:
    """Only read and write exist; a missing workspace is not found."""
    with pytest.raises(ValueError, match="Invalid editor operation"):
        await service.file_transfer.editor_file_operation(uuid.uuid4(), "delete", {})
    with pytest.raises(WorkspaceNotFoundError):
        await service.file_transfer.editor_file_operation(
            uuid.uuid4(), "read", {"path": "/x"}
        )

    editor.assert_not_awaited()


def _listing(workspace_id: str) -> Any:
    return {
        "workspace_id": workspace_id,
        "request_id": "r",
        "path": "/workspace",
        "entries": [],
    }


async def test_listings_of_the_owning_runner_reach_the_frontend(
    service: RunnerService, frontend: AsyncMock, workspace: Workspace
) -> None:
    """The runner that hosts the workspace may answer for it."""
    payload = _listing(str(workspace.id))

    await service.file_transfer.handle_files_list_result(
        payload, runner_id=str(workspace.runner_id)
    )

    frontend.assert_awaited_once_with("files:list_result", payload, str(workspace.id))


@pytest.mark.parametrize("workspace_id", ["not-a-uuid", "foreign", "unknown"])
async def test_listings_from_another_runner_are_dropped(
    service: RunnerService,
    frontend: AsyncMock,
    workspace: Workspace,
    workspace_id: str,
) -> None:
    """Ownership is fail-closed for malformed, foreign and unknown workspaces."""
    target = {
        "not-a-uuid": "not-a-uuid",
        "foreign": str(workspace.id),
        "unknown": str(uuid.uuid4()),
    }[workspace_id]
    runner_id = (
        str(uuid.uuid4()) if workspace_id == "foreign" else str(workspace.runner_id)
    )

    with capture_logs() as logs:
        await service.file_transfer.handle_files_find_result(
            {
                "workspace_id": target,
                "request_id": "r",
                "query": "q",
                "paths": [],
                "truncated": False,
            },
            runner_id=runner_id,
        )

    frontend.assert_not_awaited()
    assert [log["event"] for log in logs] == ["file_transfer_rejected"]
