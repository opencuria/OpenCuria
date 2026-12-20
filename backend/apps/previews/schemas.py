"""API schemas of the web previews."""

from __future__ import annotations

import uuid

from ninja import Schema
from pydantic import Field


class PreviewOpenIn(Schema):
    """The persistent process whose preview to open."""

    workspace_id: uuid.UUID
    #: Process UUID or exact name.
    process: str = Field(min_length=1, max_length=255)


class PreviewOut(Schema):
    """A process's preview; its URL needs the owner's login."""

    key: str
    url: str
    workspace_id: uuid.UUID
    process_id: uuid.UUID
    process_name: str


class PreviewEntryIn(Schema):
    """The page of the preview to land on."""

    path: str = Field(default="/", max_length=2000)


class PreviewEntryOut(Schema):
    """A single-use URL that logs the browser into the preview."""

    url: str
    expires_in: int


class PreviewTestLoginsQuery(Schema):
    """The workspace port of the preview page whose test logins to list."""

    port: int = Field(ge=1, le=65535)
