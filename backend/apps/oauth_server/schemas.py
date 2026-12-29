"""Schemas of the web app's endpoints: consent and connected apps."""

from __future__ import annotations

import uuid
from datetime import datetime

from ninja import Schema
from pydantic import Field


class ConsentOut(Schema):
    """An authorization request waiting for the user's decision."""

    request_id: uuid.UUID
    client_name: str = Field(..., description="The name the app gives itself")
    client_host: str | None = Field(
        None,
        description="Host of the app's metadata document URL, which vouches for "
        "the name; None for apps that registered themselves",
    )
    redirect_host: str = Field(..., description="Where the app is sent back to")
    loopback_only: bool = Field(
        ..., description="The app only returns to addresses on the user's device"
    )
    scopes: list[str]
    expires_at: datetime


class ConsentDecisionIn(Schema):
    """The user's decision on an authorization request."""

    approve: bool


class ConsentDecisionOut(Schema):
    """Where the browser goes next: back to the app."""

    redirect_url: str


class ConnectedAppOut(Schema):
    """An app with access to the user's account through OAuth."""

    id: uuid.UUID
    name: str
    host: str | None = Field(
        None, description="Host vouching for the app's name, if any"
    )
    created_at: datetime
    last_used_at: datetime | None


class ConnectedAppsOut(Schema):
    """The MCP endpoint apps connect to, and the apps connected to it."""

    mcp_url: str = Field(..., description="The URL to add in Claude and similar apps")
    apps: list[ConnectedAppOut]
