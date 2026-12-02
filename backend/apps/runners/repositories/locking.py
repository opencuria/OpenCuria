"""Lifecycle serialization boundary shared by PostgreSQL and SQLite."""

import uuid

from django.db import connection
from django.db.models import F

from apps.runners.models.runners import Runner
from apps.runners.models.workspaces import Workspace


def lock_runner(runner_id: uuid.UUID | str) -> Runner:
    """Lock runner first; SQLite needs a conditional write before graph reads.

    PostgreSQL uses row locks; SQLite has no SELECT FOR UPDATE and acquires its
    reserved writer lock with this no-op write inside the caller's transaction.
    """
    if connection.vendor == "sqlite":
        Runner.objects.filter(pk=runner_id).update(status=F("status"))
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
