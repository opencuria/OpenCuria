"""Lifecycle serialization boundary: the runner row, then the workspace row."""

import uuid

from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace


def lock_runner(runner_id: uuid.UUID | str) -> Runner:
    """Row-lock the runner in the caller's transaction, before any graph reads."""
    return Runner.objects.select_for_update().get(pk=runner_id)


def lock_workspace_on_runner(workspace_id: uuid.UUID) -> Workspace:
    """Lock the workspace's runner, then the workspace, in that order.

    Call inside the caller's transaction. Returns the locked workspace with its
    runner loaded.
    """
    runner_id = Workspace.objects.values_list("runner_id", flat=True).get(
        pk=workspace_id
    )
    lock_runner(runner_id)
    return (
        Workspace.objects.select_for_update(of=("self",))
        .select_related("runner")
        .get(pk=workspace_id)
    )
