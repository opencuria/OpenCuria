"""Phones registered by an earlier app start no Live Activity by push."""

from __future__ import annotations

import importlib
import uuid

import pytest
from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.operations import AddField, RunPython

from apps.notifications.models import MobileDevice, PushDelivery
from apps.notifications.services.devices import NotificationService
from tests.apps.notifications.conftest import registration
from tests.apps.runners.migrations.migration_fixtures import latest, migrate

MIGRATION = importlib.import_module(
    "apps.notifications.migrations.0003_activity_reconcile"
)
BEFORE = [("notifications", "0002_live_activity_start")]
AFTER = [("notifications", "0003_activity_reconcile")]

pytestmark = pytest.mark.django_db


def test_handles_sent_unasked_are_forgotten(setup, device, device_keys):
    org, user, *_ = setup
    NotificationService().register(
        user, org.id, device.id, registration(device_keys, remote_start_handle="start")
    )
    MIGRATION.forget_start_handles(apps, None)
    device = MobileDevice.objects.get(id=device.id)
    assert (device.encrypted_activity_start_handle, device.activity_start_hash) == (
        "",
        "",
    )
    assert device.encrypted_push_handle


def test_data_changes_come_after_the_new_columns():
    operations = MIGRATION.Migration.operations
    columns = [op for op in operations if isinstance(op, AddField)]
    forget = next(
        op
        for op in operations
        if isinstance(op, RunPython) and op.code is MIGRATION.forget_start_handles
    )
    assert operations.index(forget) > max(operations.index(op) for op in columns)
    assert forget.reversible


# Migrating the schema needs a real transaction, not the test's rollback. Only
# PostgreSQL refuses to index rows with pending checks: its CI job runs this too.
@pytest.mark.django_db(transaction=True)
def test_registered_devices_survive_the_migration(setup):
    org, user, *_ = setup
    try:
        migrate(BEFORE)
        old = MigrationExecutor(connection).loader.project_state(BEFORE).apps
        shown, idle = (
            old.get_model("notifications", "MobileDevice").objects.create(
                id=uuid.uuid4(),
                user_id=user.id,
                organization_id=org.id,
                platform="ios",
                encrypted_activity_handle=handle,
                encrypted_activity_start_handle="start",
                activity_start_hash="hash",
            )
            for handle in ("shown", "")
        )
        for kind in ("activity", "alert"):
            old.get_model("notifications", "PushDelivery").objects.create(
                device_id=shown.id, kind=kind, event_key=kind
            )
        migrate(AFTER)
    finally:
        # Leave the schema as every other test expects it.
        migrate(latest())

    devices = MobileDevice.objects.in_bulk()
    assert devices.keys() == {shown.id, idle.id}
    assert devices[shown.id].encrypted_activity_handle == "shown"
    assert devices[shown.id].activity_due_at is not None
    assert devices[idle.id].activity_due_at is None
    for device in devices.values():
        assert device.encrypted_activity_start_handle == ""
        assert device.activity_start_hash == ""
    assert [d.event_key for d in PushDelivery.objects.all()] == ["alert"]
