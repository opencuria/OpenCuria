"""
Organization, Membership and Invitation models for multi-tenancy.

Organizations are the central tenant concept. Runners belong to
organizations, users are members of organizations with a role, and admins
invite new members by email address.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

from apps.accounts.models import User
from common.models import creation_timestamp, update_timestamp, uuid_primary_key


class Organization(models.Model):
    """A tenant organization that owns runners and provides workspace access."""

    id = uuid_primary_key()
    name: models.CharField[str, str] = models.CharField(max_length=255)
    slug: models.SlugField[str, str] = models.SlugField(max_length=255, unique=True)
    workspace_auto_stop_timeout_minutes: models.PositiveIntegerField[
        int | None, int | None
    ] = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Automatically stop running workspaces after this many minutes of "
            "inactivity. Null disables the policy."
        ),
    )
    image_versions_to_keep: models.PositiveSmallIntegerField[int, int] = (
        models.PositiveSmallIntegerField(
            default=2,
            db_default=2,
            help_text=(
                "Number of newest ready versions kept per image. Older versions are "
                "deleted automatically once no workspace is based on them."
            ),
        )
    )
    created_at = creation_timestamp()
    updated_at = update_timestamp()

    class Meta:
        db_table = "organizations_organization"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


def optional_organization(
    *, related_name: str, help_text: str
) -> models.ForeignKey[Organization | None]:
    """Return the key of a row an organization may own (null: global or personal).

    Catalog entries such as plugins, credential services and credentials are
    organization-owned or not; deleting the organization deletes its rows.
    """
    return models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name=related_name,
        help_text=help_text,
    )


def owning_organization() -> models.ForeignKey[Organization]:
    """Return the key of a row an organization owns (deleted with it)."""
    return models.ForeignKey("organizations.Organization", on_delete=models.CASCADE)


def owning_user() -> models.ForeignKey[User]:
    """Return the key of a row a user owns (deleted with the account)."""
    return models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)


class MembershipRole(models.TextChoices):
    """Roles a user can have within an organization."""

    ADMIN = "admin", "Admin"
    MEMBER = "member", "Member"


class Membership(models.Model):
    """
    Links a user to an organization with a specific role.

    A user can belong to multiple organizations. Each membership
    defines the user's role within that organization.
    """

    id = uuid_primary_key()
    user: models.ForeignKey[User] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user_id: int
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    organization_id: uuid.UUID
    role: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=MembershipRole.choices,
        default=MembershipRole.MEMBER,
    )
    created_at = creation_timestamp()

    class Meta:
        db_table = "organizations_membership"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "organization"],
                name="unique_user_organization",
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.user} → {self.organization} ({self.role})"


class Invitation(models.Model):
    """A pending invitation of one email address into an organization.

    Only the SHA-256 hash of the link's token is stored. Accepting or revoking
    the invitation deletes it; an expired one stays listed until an admin
    renews or revokes it. Each address has at most one per organization.
    """

    id = uuid_primary_key()
    organization: models.ForeignKey[Organization] = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    organization_id: uuid.UUID
    email: models.EmailField[str, str] = models.EmailField()
    role: models.CharField[str, str] = models.CharField(
        max_length=20,
        choices=MembershipRole.choices,
        default=MembershipRole.MEMBER,
    )
    token_hash: models.CharField[str, str] = models.CharField(
        max_length=64, unique=True
    )
    invited_by: models.ForeignKey[User | None] = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    invited_by_id: int | None
    created_at = creation_timestamp()
    expires_at: models.DateTimeField[datetime, datetime] = models.DateTimeField()

    class Meta:
        db_table = "organizations_invitation"
        constraints = [
            models.UniqueConstraint(
                Lower("email"),
                models.F("organization"),
                name="unique_invitation_email",
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.email} → {self.organization} ({self.role})"
