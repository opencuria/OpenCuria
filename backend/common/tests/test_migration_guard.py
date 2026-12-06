"""Migrations match the models; unknown (pre-1.0 or newer) databases are refused."""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from common.migration_guard import unknown_migrations

pytestmark = pytest.mark.django_db


def test_models_match_the_migrations() -> None:
    call_command("makemigrations", "--check", "--dry-run", verbosity=0)


def test_migrate_accepts_a_database_of_this_build() -> None:
    assert unknown_migrations(connection) == []
    call_command("migrate", verbosity=0, interactive=False)


def test_migrate_refuses_a_database_with_unknown_opencuria_migrations() -> None:
    recorder = MigrationRecorder(connection)
    recorder.record_applied("runners", "0039_pre_release")
    recorder.record_applied("auth", "0099_third_party")  # Not an OpenCuria app.

    assert unknown_migrations(connection) == ["runners.0039_pre_release"]
    with pytest.raises(CommandError, match=r"created before OpenCuria 1\.0"):
        call_command("migrate", verbosity=0, interactive=False)
