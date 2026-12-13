"""Typed field factories the harness models repeat.

Like ``common.models``, they carry the django-stubs types once; each returns
exactly the field the models declared inline, so migrations do not change.
"""

from __future__ import annotations

from django.db import models


def blank_text(max_length: int, *, help_text: str = "") -> models.CharField[str, str]:
    """Return an optional short text column (may be blank, empty by default)."""
    return models.CharField(
        max_length=max_length, blank=True, default="", help_text=help_text
    )


def token_usage(help_text: str) -> models.JSONField[dict[str, int], dict[str, int]]:
    """Return a token usage column ``{prompt, completion, total}``."""
    return models.JSONField(default=dict, blank=True, help_text=help_text)


def skill_selection(help_text: str = "") -> models.JSONField[list[str], list[str]]:
    """Return a column of selected skill ids."""
    return models.JSONField(default=list, blank=True, help_text=help_text)
