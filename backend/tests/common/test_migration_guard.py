"""Migrations match the models; databases of other migrations are refused."""

from __future__ import annotations

import pytest
from django.apps import apps
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from common.migration_guard import PROJECT_APPS_PACKAGE, SHARED_NAME

pytestmark = pytest.mark.django_db


def migrate() -> None:
    call_command("migrate", verbosity=0, interactive=False)


def test_models_match_the_migrations() -> None:
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)


def test_migrate_accepts_a_database_of_this_build() -> None:
    migrate()


def test_migrate_accepts_the_schema_of_an_update_that_was_taken_back() -> None:
    recorder = MigrationRecorder(connection)
    recorder.record_applied("runners", "0999_of_the_newer_release")
    recorder.record_applied("auth", "0099_third_party")

    migrate()

    # The next update finds them where it left them.
    applied = recorder.applied_migrations()
    assert ("runners", "0999_of_the_newer_release") in applied


def test_migrate_refuses_a_database_from_before_these_migrations() -> None:
    ours = {
        config.label
        for config in apps.get_app_configs()
        if config.name.startswith(PROJECT_APPS_PACKAGE)
    }
    recorder = MigrationRecorder(connection)
    for app, name in list(recorder.applied_migrations()):
        if app in ours and name != SHARED_NAME:
            recorder.record_unapplied(app, name)
    recorder.record_applied("runners", "0035_pre_release")

    with pytest.raises(CommandError, match="is from before 29 November 2026"):
        migrate()
