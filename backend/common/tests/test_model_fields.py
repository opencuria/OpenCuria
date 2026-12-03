"""The shared field factories build the fields models used to declare inline."""

from __future__ import annotations

import uuid

from common.model_fields import creation_timestamp, update_timestamp, uuid_primary_key


def test_uuid_primary_key_is_random_and_never_edited() -> None:
    _, path, args, kwargs = uuid_primary_key().deconstruct()

    assert (path, args) == ("django.db.models.UUIDField", [])
    assert kwargs == {"primary_key": True, "default": uuid.uuid4, "editable": False}


def test_timestamps_are_set_on_insert_and_on_every_save() -> None:
    _, created_path, _, created = creation_timestamp().deconstruct()
    _, updated_path, _, updated = update_timestamp().deconstruct()

    assert created_path == updated_path == "django.db.models.DateTimeField"
    assert created == {"auto_now_add": True}
    assert updated == {"auto_now": True}


def test_each_call_builds_a_new_field() -> None:
    assert uuid_primary_key() is not uuid_primary_key()
