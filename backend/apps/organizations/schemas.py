"""Pydantic schemas for the organizations REST API."""

from __future__ import annotations

import uuid
from datetime import datetime

from ninja import Schema


class OrganizationCreateIn(Schema):
    """Request schema for creating an organization."""

    name: str


class OrganizationOut(Schema):
    """Response schema for an organization."""

    id: uuid.UUID
    name: str
    slug: str
    role: str
    workspace_auto_stop_timeout_minutes: int | None = None
    image_versions_to_keep: int = 2
    created_at: datetime


class OrganizationWorkspacePolicyUpdateIn(Schema):
    """Partial update of org workspace policy; omitted fields stay unchanged."""

    workspace_auto_stop_timeout_minutes: int | None = None
    image_versions_to_keep: int | None = None


class UserOrgOut(Schema):
    """Organization info within a user response."""

    id: uuid.UUID
    name: str
    slug: str
    role: str
    created_at: datetime


class UserWithOrgsOut(Schema):
    """Response schema for the current user with their organizations."""

    id: int
    email: str
    first_name: str
    last_name: str
    #: Whether the user administers the instance (e.g. its instance runners).
    is_instance_admin: bool = False
    #: Whether the user signs in with a local password (SSO accounts may not).
    has_password: bool = True
    organizations: list[UserOrgOut] = []
