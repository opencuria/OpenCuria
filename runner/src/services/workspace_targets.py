"""Workspace lookups the composition root injects into the services."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from src.models import WorkspaceInfo
from src.runtime.base import RuntimeBackend


@dataclass(frozen=True)
class WorkspaceTargets:
    """Resolve a workspace id to its cached state and its runtime backend.

    The registry provides both lookups: ``get_cached`` raises ``ValueError``
    for an unknown workspace, ``get_runtime`` additionally ``RuntimeError``
    when no runtime is available.
    """

    get_cached: Callable[[uuid.UUID], WorkspaceInfo]
    get_runtime: Callable[[uuid.UUID], RuntimeBackend]

    def running(self, workspace_id: uuid.UUID) -> tuple[WorkspaceInfo, RuntimeBackend]:
        """Return the workspace and its runtime; raise without an instance."""
        info = self.get_cached(workspace_id)
        runtime = self.get_runtime(workspace_id)
        if not info.instance_id:
            raise RuntimeError("Workspace has no instance assigned")
        return info, runtime
