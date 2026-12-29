"""Refuse databases whose migrations are not the ones of this code.

On 29 November 2026 the migrations started afresh with new ``0001_initial`` ones. An
older database records the same names next to later ones, so ``migrate`` would treat its
schema as current. The ``pre_migrate`` receiver aborts before that.

Unknown migrations on top of a newer schema are welcome: an update that is taken back
leaves the database on the schema of the newer release, and migrations only add to it.
"""

from __future__ import annotations

from django.apps import apps as installed_apps
from django.core.management.base import CommandError
from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.loader import MigrationLoader

#: Python package of the OpenCuria Django apps.
PROJECT_APPS_PACKAGE = "apps."
#: The names an older database shares with this build.
SHARED_NAME = "0001_initial"


def predates_migrations(connection: BaseDatabaseWrapper) -> bool:
    """Return whether the database is from before the migrations started afresh.

    It has migrations this build does not know and none of those that followed its
    first ones.
    """
    loader = MigrationLoader(connection)
    labels = {
        config.label
        for config in installed_apps.get_app_configs()
        if config.name.startswith(PROJECT_APPS_PACKAGE)
    }
    applied = {(app, name) for app, name in loader.applied_migrations if app in labels}
    known = applied & set(loader.graph.nodes)
    return known != applied and all(name == SHARED_NAME for _, name in known)


def refuse_older_database(*, using: str, **_signal: object) -> None:
    """``pre_migrate`` receiver: abort before any migration touches the database."""
    if predates_migrations(connections[using]):
        raise CommandError(
            "The database is from before 29 November 2026, when its schema started "
            "afresh. OpenCuria needs a fresh install."
        )
