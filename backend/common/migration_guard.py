"""Refuse databases whose migrations this OpenCuria build does not know.

The 1.0 schema starts with fresh ``0001_initial`` migrations. A pre-1.0
database records the same names next to later ones, so ``migrate`` would
treat its old schema as current; a database migrated by a newer build cannot
be downgraded either. The ``pre_migrate`` receiver aborts before both.
"""

from __future__ import annotations

from typing import Any

from django.apps import AppConfig
from django.apps import apps as installed_apps
from django.core.management.base import CommandError
from django.db import connections
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.migrations.loader import MigrationLoader

#: Python package of the OpenCuria Django apps.
PROJECT_APPS_PACKAGE = "apps."


def unknown_migrations(connection: BaseDatabaseWrapper) -> list[str]:
    """Applied migrations of OpenCuria apps that the migration graph lacks."""
    loader = MigrationLoader(connection)
    labels = {
        config.label
        for config in installed_apps.get_app_configs()
        if config.name.startswith(PROJECT_APPS_PACKAGE)
    }
    return sorted(
        f"{app}.{name}"
        for app, name in loader.applied_migrations
        if app in labels and (app, name) not in loader.graph.nodes
    )


def refuse_unknown_migrations(sender: AppConfig, *, using: str, **kwargs: Any) -> None:
    """``pre_migrate`` receiver: abort before any migration touches the database."""
    unknown = unknown_migrations(connections[using])
    if unknown:
        raise CommandError(
            f"The database has migrations this build does not know ({unknown[0]}, "
            f"{len(unknown)} in total): it was created before OpenCuria 1.0 or "
            "migrated by a newer build. Pre-1.0 databases need a fresh install; "
            "downgrades are not supported."
        )
