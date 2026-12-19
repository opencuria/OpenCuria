"""Pydantic schemas for the organizations REST API."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from ninja import Schema
from pydantic import Field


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


# ---------------------------------------------------------------------------
# Members and invitations, for admins
# ---------------------------------------------------------------------------

#: The roles a member can have.
Role = Literal["admin", "member"]


class MemberOut(Schema):
    """A member of an organization, as its admins see them."""

    user_id: int
    email: str
    first_name: str
    last_name: str
    role: Role
    is_active: bool = Field(..., description="False: the account is deactivated")
    has_password: bool = Field(
        ..., description="Whether the account signs in with a password (not SSO only)"
    )
    joined_at: datetime


class MemberRoleIn(Schema):
    """Request schema for changing another member's role."""

    role: Role


class PasswordResetLinkOut(Schema):
    """A link that lets a member set a new password, shown to the admin once."""

    url: str
    expires_at: datetime


class InvitationCreateIn(Schema):
    """Request schema for inviting an email address."""

    email: str = Field(..., max_length=254)
    role: Role = "member"


class InvitationOut(Schema):
    """An open invitation; expired ones stay until renewed or revoked."""

    id: uuid.UUID
    email: str
    role: Role
    invited_by: str = Field(..., description="Name or email of the inviter")
    created_at: datetime
    expires_at: datetime
    expired: bool


class IssuedInvitationOut(InvitationOut):
    """An invitation with its new link: shown once, the old link stops working."""

    url: str
    email_sent: bool = Field(..., description="Whether the link went out by email")


# ---------------------------------------------------------------------------
# Invitation links, for the invited person
# ---------------------------------------------------------------------------


class InvitationLinkIn(Schema):
    """The token of an invitation link."""

    token: str = Field(..., max_length=128)


class InvitationPreviewOut(Schema):
    """What an invitation link offers, shown before joining."""

    organization_name: str
    email: str
    role: Role
    invited_by: str
    account_exists: bool = Field(
        ..., description="Whether the invited address has an account to sign in with"
    )
    expires_at: datetime


class InvitationRegisterIn(InvitationLinkIn):
    """Request schema for creating the invited account and joining."""

    first_name: str = Field("", max_length=150)
    last_name: str = Field("", max_length=150)
    password: str


class InvitationAcceptedOut(Schema):
    """The organization the signed-in user joined."""

    organization: UserOrgOut
