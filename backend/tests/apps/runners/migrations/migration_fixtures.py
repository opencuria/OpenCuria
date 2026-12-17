"""Moving the test database between migrations of the runners app."""

from __future__ import annotations

from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def migrate(targets: list[tuple[str, str]]) -> None:
    """Migrate the test database to *targets*."""
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)


def latest() -> list[tuple[str, str]]:
    """The newest migrations of every app, which every other test expects.

    Migrating this app back also unapplies the migrations of other apps that
    depend on it, so restoring only its own leaf would leave them unapplied.
    """
    return MigrationExecutor(connection).loader.graph.leaf_nodes()
