"""Phones registered by an earlier app start no Live Activity by push."""

from __future__ import annotations

import importlib

import pytest
from django.apps import apps
from django.db.migrations.operations import AddField, RunPython

from apps.notifications.models import MobileDevice
from apps.notifications.services.devices import NotificationService
from tests.apps.notifications.conftest import registration

MIGRATION = importlib.import_module(
    "apps.notifications.migrations.0003_activity_reconcile"
)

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
