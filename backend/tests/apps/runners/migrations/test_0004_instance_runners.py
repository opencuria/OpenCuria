"""Workspaces take their runner's organization; runners may then have none."""

from __future__ import annotations

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.runners.models.workspaces import Workspace
from tests.apps.runners.factories import create_org, create_runner, create_workspace

BEFORE = [("runners", "0003_workspace_sharing")]


def _migrate(targets: list[tuple[str, str]]) -> None:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def _latest() -> list[tuple[str, str]]:
    return MigrationExecutor(connection).loader.graph.leaf_nodes("runners")


# Migrating the schema needs a real transaction, not the test's rollback.
@pytest.mark.django_db(transaction=True)
def test_existing_workspaces_belong_to_their_runners_organization(user):
    first, second = create_runner(create_org()), create_runner(create_org())
    workspaces = [
        create_workspace(runner=runner, created_by=user) for runner in (first, second)
    ]
    try:
        _migrate(BEFORE)
        _migrate(_latest())
    finally:
        # Leave the schema as every other test expects it.
        _migrate(_latest())

    assert [
        Workspace.objects.get(id=workspace.id).organization_id
        for workspace in workspaces
    ] == [first.organization_id, second.organization_id]

