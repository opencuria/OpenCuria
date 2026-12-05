"""Tests for FileManager mention search."""

from __future__ import annotations

import uuid

import pytest
from typing_extensions import override

from src.config import RunnerSettings
from src.models import WorkspaceInfo
from src.runtime.base import GuestCommand
from src.service import WorkspaceService
from src.services.files import (
    FIND_FILES_DEFAULT_LIMIT,
    build_find_files_command,
    sanitize_find_query,
)
from tests.support.runtime import FakeRuntime


def _service() -> tuple[WorkspaceService, DummyRuntime, uuid.UUID]:
    runtime = DummyRuntime()
    svc = WorkspaceService(runtime=runtime, settings=RunnerSettings())
    workspace_id = uuid.uuid4()
    svc.registry._cache[workspace_id] = WorkspaceInfo(
        workspace_id=workspace_id,
        instance_id="instance-1",
        status="running",
    )
    return svc, runtime, workspace_id


class DummyRuntime(FakeRuntime):
    """Runtime double answering every guest command with one fixed result."""

    def __init__(self) -> None:
        self.answer: tuple[int, str] = (0, "")

    @override
    async def _run_command(
        self, instance_id: str, command: GuestCommand
    ) -> tuple[int, str]:
        return self.answer


def test_build_find_files_command_prunes_and_caps() -> None:
    command = build_find_files_command("src/a.ts", 50)
    assert command[:2] == ["bash", "-lc"]
    pipeline = command[2]
    assert "-name '.git'" in pipeline or "-name .git" in pipeline
    assert "node_modules" in pipeline
    assert "-ipath" in pipeline
    assert "*src/a.ts*" in pipeline
    assert f"head -n {FIND_FILES_DEFAULT_LIMIT + 1}" in pipeline


def test_build_find_files_command_empty_query_has_no_ipath() -> None:
    pipeline = build_find_files_command("", 8)[2]
    assert "-ipath" not in pipeline
    assert "head -n 9" in pipeline


def test_sanitize_find_query_rejects_globs_and_traversal() -> None:
    with pytest.raises(ValueError, match="Invalid find query"):
        sanitize_find_query("foo*")
    with pytest.raises(ValueError, match="Invalid find query"):
        sanitize_find_query("../etc/passwd")
    assert sanitize_find_query("src/a.ts") == "src/a.ts"
    assert sanitize_find_query("") == ""


@pytest.mark.asyncio
async def test_find_files_parses_depth_prefixed_output() -> None:
    svc, runtime, workspace_id = _service()
    runtime.answer = (
        0,
        "1\t/workspace/README.md\n2\t/workspace/src/a.ts\n",
    )
    result = await svc.files.find_files(workspace_id, query="a", limit=50)
    assert result["truncated"] is False
    assert result["paths"] == [
        {"name": "README.md", "path": "/workspace/README.md"},
        {"name": "a.ts", "path": "/workspace/src/a.ts"},
    ]


@pytest.mark.asyncio
async def test_find_files_treats_sigpipe_as_success_and_truncates() -> None:
    svc, runtime, workspace_id = _service()
    runtime.answer = (
        141,
        "\n".join(
            f"1\t/workspace/f{i}.txt" for i in range(FIND_FILES_DEFAULT_LIMIT + 1)
        ),
    )
    result = await svc.files.find_files(workspace_id, query="", limit=50)
    assert result["truncated"] is True
    assert len(result["paths"]) == FIND_FILES_DEFAULT_LIMIT


@pytest.mark.asyncio
async def test_find_files_rejects_non_workspace_paths() -> None:
    svc, runtime, workspace_id = _service()
    runtime.answer = (0, "1\t/etc/passwd\n")
    result = await svc.files.find_files(workspace_id)
    assert result["paths"] == []
