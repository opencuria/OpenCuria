"""Tests for the views the app services read from runner records."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from apps.mobile_apps.services.ports import ProcessView, process_view


def test_process_views_copy_the_fields_by_name() -> None:
    """Runner models stay in the runners app; only named fields are read."""
    process_id = uuid.uuid4()
    record = SimpleNamespace(
        id=process_id,
        name="api",
        kind="persistent",
        status="running",
        pid=42,
        exit_code=None,
        log_path="/workspace/.opencuria/processes/api.log",
        command="secret --token",
    )

    assert process_view(record) == ProcessView(
        id=process_id,
        name="api",
        kind="persistent",
        status="running",
        pid=42,
        exit_code=None,
        log_path="/workspace/.opencuria/processes/api.log",
    )


def test_records_without_a_field_are_refused() -> None:
    """A record that lacks a field is a programming error, not a blank view."""
    with pytest.raises(AttributeError):
        process_view(SimpleNamespace(id=uuid.uuid4(), name="api"))
