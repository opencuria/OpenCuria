"""The harness field factories build the fields the models used to declare inline."""

from __future__ import annotations

from apps.harness.models.fields import blank_text, skill_selection, token_usage


def test_blank_text_is_an_optional_bounded_string():
    _, path, _, kwargs = blank_text(40, help_text="Label").deconstruct()
    assert path == "django.db.models.CharField"
    assert kwargs == {
        "max_length": 40,
        "blank": True,
        "default": "",
        "help_text": "Label",
    }


def test_json_columns_default_to_fresh_empty_containers():
    _, usage_path, _, usage = token_usage("Tokens").deconstruct()
    _, _, _, skills = skill_selection().deconstruct()
    assert usage_path == "django.db.models.JSONField"
    assert usage == {"default": dict, "blank": True, "help_text": "Tokens"}
    assert skills == {"default": list, "blank": True}
