"""Fixtures for Git service tests over real scratch repositories."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from src.services.git.protocol import GitResult
from src.services.git.service import GitService
from tests.support.git import FakeGitRuntime, git_service, inner_argv


@pytest.fixture(autouse=True)
def _isolated_git(git_env: None) -> None:
    """Every Git test runs without the host's Git configuration."""


@dataclass
class GitWorkspace:
    """One running workspace whose ``/workspace`` is a scratch directory."""

    root: Path
    runtime: FakeGitRuntime
    service: GitService
    workspace_id: uuid.UUID

    async def op(
        self, operation: str, repo: str | None = "repo", **args: Any
    ) -> GitResult:
        """Call the public RPC entry point; ``repo`` is relative to /workspace."""
        path = None if repo is None else f"/workspace/{repo}".rstrip("/")
        return await self.service.execute_git_operation(
            self.workspace_id, operation, path, args
        )

    def argv_since(self, start: int) -> list[list[str]]:
        """Return the unwrapped argv of every guest command after *start*."""
        return [inner_argv(call) for call in self.runtime.calls[start:]]


@pytest.fixture
def ws(tmp_path: Path) -> GitWorkspace:
    """Provide a Git service whose workspace root is ``tmp_path``."""
    runtime = FakeGitRuntime(tmp_path)
    service, workspace_id = git_service(runtime)
    return GitWorkspace(Path(runtime.workspace_root), runtime, service, workspace_id)
