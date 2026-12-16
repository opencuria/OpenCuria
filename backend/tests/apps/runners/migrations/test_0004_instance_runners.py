"""Workspaces take their runner's organization; runners may then have none."""

from __future__ import annotations

import importlib

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.operations import AddField, AlterField, RunPython

from apps.runners.models.workspaces import Workspace
from tests.apps.runners.factories import create_org, create_runner, create_workspace

MIGRATION = importlib.import_module("apps.runners.migrations.0004_instance_runners")
BEFORE = [("runners", "0003_workspace_sharing")]
AFTER = [("runners", "0004_instance_runners")]


def _migrate(targets: list[tuple[str, str]]) -> None:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def _latest() -> list[tuple[str, str]]:
    """The newest migration of the app, which every other test expects."""
    return MigrationExecutor(connection).loader.graph.leaf_nodes("runners")


def test_workspaces_get_their_organization_before_it_becomes_required():
    operations = MIGRATION.Migration.operations
    added, required = [
        operation
        for operation in operations
        if isinstance(operation, (AddField, AlterField))
        and (operation.model_name, operation.name) == ("workspace", "organization")
    ]
    [backfill] = [
        operation for operation in operations if isinstance(operation, RunPython)
    ]

    assert (added.field.null, required.field.null) == (True, False)
    assert (
        operations.index(added)
        < operations.index(backfill)
        < operations.index(required)
    )
    # Rolling back drops the column, so the backfill has nothing to undo.
    assert backfill.reversible


# Migrating the schema needs a real transaction, not the test's rollback.
@pytest.mark.django_db(transaction=True)
def test_existing_workspaces_belong_to_their_runners_organization(user):
    first, second = create_runner(create_org()), create_runner(create_org())
    workspaces = [
        create_workspace(runner=runner, created_by=user) for runner in (first, second)
    ]
    try:
        _migrate(BEFORE)
        _migrate(AFTER)
    finally:
        # Leave the schema as every other test expects it.
        _migrate(_latest())

    assert [
        Workspace.objects.get(id=workspace.id).organization_id
        for workspace in workspaces
    ] == [first.organization_id, second.organization_id]
