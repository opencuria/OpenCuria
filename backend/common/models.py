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
