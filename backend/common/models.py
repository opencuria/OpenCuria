"""Typed field factories shared by the apps' models.

Pyright cannot solve the generics of a bare django-stubs field, so models
would spell out the same annotation for these common fields again and
again; the factories carry the types once. The fields are exactly what the
models declared inline before, so migrations do not change.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from django.db import models


def uuid_primary_key() -> models.UUIDField[uuid.UUID, uuid.UUID]:
    """Return a random UUID primary key, set on creation and never edited."""
    return models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)


def creation_timestamp() -> models.DateTimeField[datetime, datetime]:
    """Return the time a row was created (set once, on insert)."""
    return models.DateTimeField(auto_now_add=True)


def update_timestamp() -> models.DateTimeField[datetime, datetime]:
    """Return the time a row was last saved (set on every save)."""
    return models.DateTimeField(auto_now=True)


def uuid_reference(*, help_text: str = "") -> models.UUIDField[uuid.UUID, uuid.UUID]:
    """Return the required UUID of a row kept elsewhere (no foreign key)."""
    return models.UUIDField(help_text=help_text)


def optional_uuid_reference(
    *, help_text: str = ""
) -> models.UUIDField[uuid.UUID | None, uuid.UUID | None]:
    """Return the optional UUID of a row kept elsewhere (no foreign key)."""
    return models.UUIDField(null=True, blank=True, help_text=help_text)


def optional_timestamp() -> models.DateTimeField[datetime | None, datetime | None]:
    """Return a moment that is unset until it happens (e.g. ``resolved_at``)."""
    return models.DateTimeField(null=True, blank=True)


def blank_char(max_length: int) -> models.CharField[str, str]:
    """Return an optional short text that is ``""`` when unset."""
    return models.CharField(max_length=max_length, blank=True, default="")
