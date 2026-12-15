"""Sharing arrives private: existing and raw-inserted workspaces stay owner-only."""

from __future__ import annotations

import importlib
import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from apps.runners.models.workspaces import Workspace
from common.workspace_sharing import WorkspaceSharing
from tests.apps.runners.factories import create_workspace

MIGRATION = importlib.import_module("apps.runners.migrations.0003_workspace_sharing")
BEFORE = [("runners", "0002_process_previews")]
AFTER = [("runners", "0003_workspace_sharing")]


def _migrate(targets: list[tuple[str, str]]) -> None:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def test_the_field_defaults_to_private_in_python_and_in_the_database():
    [operation] = MIGRATION.Migration.operations
    assert (operation.model_name, operation.name) == ("workspace", "sharing")
    assert operation.field.default == WorkspaceSharing.PRIVATE
    assert operation.field.db_default == WorkspaceSharing.PRIVATE
    assert [value for value, _ in operation.field.choices] == list(WorkspaceSharing)


# Migrating the schema needs a real transaction, not the test's rollback.
@pytest.mark.django_db(transaction=True)
def test_workspaces_existing_before_the_migration_become_private(runner, user):
    workspace = create_workspace(
        runner=runner, created_by=user, sharing=WorkspaceSharing.MANAGE
    )
    try:
        _migrate(BEFORE)
        _migrate(AFTER)
    finally:
        # Leave the schema as every other test expects it.
        _migrate(AFTER)

    assert Workspace.objects.get(id=workspace.id).sharing == WorkspaceSharing.PRIVATE


@pytest.mark.django_db
def test_rows_inserted_without_a_sharing_are_private(runner, user):
    """The database default covers writers that predate the column."""
    workspace = create_workspace(
        runner=runner, created_by=user, sharing=WorkspaceSharing.USE
    )
    # The model as it was before the migration inserts rows without the column.
    before = MigrationExecutor(connection).loader.project_state(BEFORE)
    previous_model = before.apps.get_model("runners", "Workspace")
    row = previous_model.objects.values().get(id=workspace.id)
    copy_id = uuid.uuid4()

    previous_model.objects.create(**{**row, "id": copy_id})

    assert Workspace.objects.get(id=copy_id).sharing == WorkspaceSharing.PRIVATE
