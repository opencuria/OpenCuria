"""Workspace lookups: cached state plus runtime, refused without an instance."""

from __future__ import annotations

import uuid

import pytest

from src.models import WorkspaceInfo
from src.services.workspace_targets import WorkspaceTargets
from tests.support.runtime import FakeRuntime, runtime_of

WORKSPACE = uuid.UUID(int=7)


def _unknown(workspace_id: uuid.UUID) -> WorkspaceInfo:
    raise ValueError(f"Workspace {workspace_id} not found")


def test_running_returns_the_cached_workspace_and_its_runtime():
    runtime = FakeRuntime()
    info = WorkspaceInfo(WORKSPACE, "instance-7", "running")
    targets = WorkspaceTargets(lambda _id: info, runtime_of(runtime))

    assert targets.running(WORKSPACE) == (info, runtime)


def test_running_refuses_a_workspace_without_an_instance():
    targets = WorkspaceTargets(
        lambda workspace_id: WorkspaceInfo(workspace_id, "", "creating"),
        runtime_of(FakeRuntime()),
    )

    with pytest.raises(RuntimeError, match="Workspace has no instance assigned"):
        targets.running(WORKSPACE)


def test_unknown_workspaces_and_missing_runtimes_propagate():
    def no_runtime(_workspace_id: uuid.UUID) -> FakeRuntime:
        raise RuntimeError("No runtime available")

    with pytest.raises(ValueError, match="not found"):
        WorkspaceTargets(_unknown, runtime_of(FakeRuntime())).running(WORKSPACE)
    with pytest.raises(RuntimeError, match="No runtime available"):
        WorkspaceTargets(
            lambda workspace_id: WorkspaceInfo(workspace_id, "instance", "running"),
            no_runtime,
        ).running(WORKSPACE)
