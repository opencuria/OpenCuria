"""Workspaces and their lifecycle commands keep no repository URLs."""

from __future__ import annotations

import importlib
import uuid

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.operations import RemoveField, RunPython

from apps.runners.enums import TaskType
from apps.runners.models.workspaces import LifecycleCommand
from apps.runners.repositories.lifecycle import NewTask, TaskRepository

MIGRATION = importlib.import_module(
    "apps.runners.migrations.0005_remove_workspace_repos"
)
BEFORE = [("runners", "0004_instance_runners")]
AFTER = [("runners", "0005_remove_workspace_repos")]


def _migrate(targets: list[tuple[str, str]]) -> None:
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def _latest() -> list[tuple[str, str]]:
    """The newest migration of the app, which every other test expects."""
    return MigrationExecutor(connection).loader.graph.leaf_nodes("runners")


def test_the_column_goes_before_the_commands_are_cleaned():
    operations = MIGRATION.Migration.operations
    [removed] = [op for op in operations if isinstance(op, RemoveField)]
    [cleanup] = [op for op in operations if isinstance(op, RunPython)]

    assert (removed.model_name, removed.name) == ("workspace", "repos")
    assert operations.index(removed) < operations.index(cleanup)
    # Rolling back restores an empty column; there is nothing to put back.
    assert cleanup.reversible


def _command(runner, workspace, payload: dict[str, object]) -> LifecycleCommand:
    task = TaskRepository.create(
        NewTask(
            task_id=uuid.uuid4(),
            runner=runner,
            workspace=workspace,
            task_type=TaskType.CREATE_WORKSPACE,
            operation_payload=payload,
        )
    )
    return LifecycleCommand.objects.get(task=task)


# Migrating the schema needs a real transaction, not the test's rollback.
@pytest.mark.django_db(transaction=True)
def test_stored_create_commands_lose_their_repository_urls(runner, workspace):
    stored = _command(
        runner,
        workspace,
        {
            "workspace_id": str(workspace.id),
            "repos": ["https://github.com/acme/api.git"],
            "workspace_name": "api",
        },
    )
    before = dict(stored.payload)
    assert before["repos"] == ["https://github.com/acme/api.git"]
    try:
        _migrate(BEFORE)
        _migrate(AFTER)
    finally:
        # Leave the schema as every other test expects it.
        _migrate(_latest())

    stored.refresh_from_db()
    assert stored.payload == {k: v for k, v in before.items() if k != "repos"}
