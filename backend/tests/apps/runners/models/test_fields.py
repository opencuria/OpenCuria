"""The runners field factories build the fields the models used to declare inline."""

from __future__ import annotations

from django.db import models

from apps.runners.models.fields import (
    blank_text,
    counter,
    diagnostic_text,
    optional_timestamp,
    task_link,
)


def test_optional_timestamps_are_null_until_set():
    _, path, _, kwargs = optional_timestamp("When it ended.").deconstruct()
    assert path == "django.db.models.DateTimeField"
    assert kwargs == {"null": True, "blank": True, "help_text": "When it ended."}


def test_texts_and_counters_default_to_empty_and_zero():
    _, text_path, _, text = blank_text("Notes").deconstruct()
    _, count_path, _, count = counter().deconstruct()
    _, _, _, diagnostic = diagnostic_text().deconstruct()
    assert (text_path, count_path) == (
        "django.db.models.TextField",
        "django.db.models.PositiveIntegerField",
    )
    assert text == {"blank": True, "default": "", "help_text": "Notes"}
    assert count == {"default": 0}
    assert diagnostic == {"blank": True}


def test_task_links_clear_when_the_task_goes_and_keep_no_reverse_accessor():
    _, path, _, kwargs = task_link("build_task_id").deconstruct()
    assert path == "django.db.models.ForeignKey"
    assert kwargs == {
        "to": "runners.task",
        "on_delete": models.SET_NULL,
        "null": True,
        "blank": True,
        "related_name": "+",
        "db_column": "build_task_id",
    }


def test_each_call_builds_a_new_field():
    assert counter() is not counter()
