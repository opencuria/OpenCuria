"""
Repository layer for the organizations app.

Encapsulates all database queries for Organization and Membership models.
"""

from __future__ import annotations

import uuid

from django.db.models import QuerySet

from apps.accounts.models import User

from .models import Membership, MembershipRole, Organization

# ---------------------------------------------------------------------------
# Organization Repository
# ---------------------------------------------------------------------------


class OrganizationRepository:
    """Data access for Organization records."""

    @staticmethod
    def get_by_id(org_id: uuid.UUID) -> Organization | None:
        """Fetch an organization by its ID."""
        return Organization.objects.filter(id=org_id).first()

    @staticmethod
    def get_by_slug(slug: str) -> Organization | None:
        """Fetch an organization by its slug."""
        return Organization.objects.filter(slug=slug).first()

    @staticmethod
    def create(*, name: str, slug: str) -> Organization:
        """Create a new organization."""
        return Organization.objects.create(name=name, slug=slug)

    @staticmethod
    def update_workspace_auto_stop_timeout(
        organization: Organization,
        timeout_minutes: int | None,
    ) -> Organization:
        """Persist the org-wide workspace inactivity timeout policy."""
        organization.workspace_auto_stop_timeout_minutes = timeout_minutes
        organization.save(
            update_fields=["workspace_auto_stop_timeout_minutes", "updated_at"]
        )
        return organization

    @staticmethod
    def update_image_versions_to_keep(
        organization: Organization, keep: int
    ) -> Organization:
        """Persist how many newest image versions are always retained."""
        organization.image_versions_to_keep = keep
        organization.save(update_fields=["image_versions_to_keep", "updated_at"])
        return organization

    @staticmethod
    def list_for_user(user: User) -> QuerySet[Organization]:
        """Return all organizations a user is a member of."""
        return Organization.objects.filter(
            memberships__user=user,
        ).distinct()


# ---------------------------------------------------------------------------
# Membership Repository
# ---------------------------------------------------------------------------


class MembershipRepository:
    """Data access for Membership records."""

    @staticmethod
    def get_for_user_and_org(
        user_id: int, org_id: uuid.UUID, *, lock: bool = False
    ) -> Membership | None:
        """Fetch a user's membership and related identity by durable IDs."""
        query = Membership.objects.filter(
            user_id=user_id, organization_id=org_id
        ).select_related("user", "organization")
        if lock:
            query = query.select_for_update()
        return query.first()

    @staticmethod
    def get(user: User, organization: Organization) -> Membership | None:
        """Fetch a specific membership."""
        return Membership.objects.filter(
            user=user,
            organization=organization,
        ).first()

    @staticmethod
    def get_active(user: User, organization: Organization) -> Membership | None:
        """Fetch a membership only while its user account is active."""
        return Membership.objects.filter(
            user=user,
            organization=organization,
            user__is_active=True,
        ).first()

    @staticmethod
    def create(
        *,
        user: User,
        organization: Organization,
        role: MembershipRole = MembershipRole.MEMBER,
    ) -> Membership:
        """Create a new membership."""
        return Membership.objects.create(
            user=user,
            organization=organization,
            role=role,
        )

    @staticmethod
    def ensure_admin(user: User, organization: Organization) -> None:
        """Make *user* an admin of *organization*, adding the membership if needed."""
        Membership.objects.get_or_create(
            user=user,
            organization=organization,
            defaults={"role": MembershipRole.ADMIN},
        )
        Membership.objects.filter(user=user, organization=organization).exclude(
            role=MembershipRole.ADMIN
        ).update(role=MembershipRole.ADMIN)

    @staticmethod
    def list_active_for_organization(org_id: uuid.UUID) -> list[Membership]:
        """List memberships of active users with the user loaded."""
        return list(
            Membership.objects.filter(
                organization_id=org_id, user__is_active=True
            ).select_related("user")
        )

    @staticmethod
    def list_for_user(user: User) -> QuerySet[Membership]:
        """List all memberships for a user."""
        return Membership.objects.filter(
            user=user,
        ).select_related("organization")

    @staticmethod
    def is_admin(user: User, organization: Organization) -> bool:
        """Check if a user is an admin of an organization."""
        return Membership.objects.filter(
            user=user,
            organization=organization,
            role=MembershipRole.ADMIN,
        ).exists()
