"""Typed field factories and JSON column types the runners models repeat.

Like ``common.models``, the factories carry the django-stubs types once; each
returns exactly the field the models declared inline, so migrations do not
change.
"""

from __future__ import annotations

from datetime import datetime

from django.db import models
from pydantic import JsonValue

#: A JSON object column (lifecycle payloads, recipes, resource metadata).
JsonObject = dict[str, JsonValue]
#: Per-VM usage counters of a metrics sample, keyed by workspace id.
VmMetricsColumn = dict[str, dict[str, float]]


def optional_timestamp(
    help_text: str = "",
) -> models.DateTimeField[datetime | None, datetime | None]:
    """Return a moment that may not have happened yet (null until set)."""
    return models.DateTimeField(null=True, blank=True, help_text=help_text)


def blank_text(help_text: str = "") -> models.TextField[str, str]:
    """Return an optional long text column (empty by default)."""
    return models.TextField(blank=True, default="", help_text=help_text)


def counter(help_text: str = "") -> models.PositiveIntegerField[int, int]:
    """Return a non-negative count column, zero by default."""
    return models.PositiveIntegerField(default=0, help_text=help_text)
