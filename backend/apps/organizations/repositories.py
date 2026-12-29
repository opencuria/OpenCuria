"""
Repository layer for the organizations app.

Encapsulates all database queries for Organization, Membership and
Invitation models.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from django.db.models import QuerySet

from apps.accounts.models import User

from .models import Invitation, Membership, MembershipRole, Organization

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
    def lock(org_id: uuid.UUID) -> Organization | None:
        """Row-lock the organization so member changes run one at a time."""
        return Organization.objects.select_for_update().filter(id=org_id).first()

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
    def list_for_organization(org_id: uuid.UUID) -> list[Membership]:
        """List every membership of an organization with its user, by name."""
        return list(
            Membership.objects.filter(organization_id=org_id)
            .select_related("user")
            .order_by("user__first_name", "user__last_name", "user__email")
        )

    @staticmethod
    def exists_for_email(org_id: uuid.UUID, email: str) -> bool:
        """Whether an account with *email* (ignoring case) is a member."""
        return Membership.objects.filter(
            organization_id=org_id, user__email__iexact=email
        ).exists()

    @staticmethod
    def organization_ids_of(user_id: int) -> set[uuid.UUID]:
        """Return the organizations a user belongs to."""
        return set(
            Membership.objects.filter(user_id=user_id).values_list(
                "organization_id", flat=True
            )
        )

    @staticmethod
    def administered_organization_ids(user_id: int) -> set[uuid.UUID]:
        """Return the organizations a user is an admin of."""
        return set(
            Membership.objects.filter(
                user_id=user_id, role=MembershipRole.ADMIN
            ).values_list("organization_id", flat=True)
        )

    @staticmethod
    def set_role(membership: Membership, role: MembershipRole) -> Membership:
        """Persist a new role."""
        membership.role = role
        membership.save(update_fields=["role"])
        return membership

    @staticmethod
    def delete(membership: Membership) -> None:
        """Delete a membership; ``pre_delete`` receivers revoke its live access."""
        membership.delete()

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


# ---------------------------------------------------------------------------
# Invitation Repository
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InvitationTerms:
    """What an invitation offers: a role, through one link, until it expires."""

    role: MembershipRole
    token_hash: str
    invited_by: User
    expires_at: datetime


class InvitationRepository:
    """Data access for Invitation records."""

    @staticmethod
    def list_for_organization(org_id: uuid.UUID) -> list[Invitation]:
        """List an organization's invitations with their inviter, newest first."""
        return list(
            Invitation.objects.filter(organization_id=org_id)
            .select_related("invited_by")
            .order_by("-created_at")
        )

    @staticmethod
    def get_for_organization(
        invitation_id: uuid.UUID, org_id: uuid.UUID
    ) -> Invitation | None:
        """Fetch one invitation of an organization."""
        return (
            Invitation.objects.filter(id=invitation_id, organization_id=org_id)
            .select_related("invited_by")
            .first()
        )

    @staticmethod
    def get_by_token_hash(token_hash: str, *, lock: bool = False) -> Invitation | None:
        """Fetch the invitation of a link with its organization and inviter.

        ``lock`` row-locks only the invitation: PostgreSQL cannot lock the
        optional inviter, which an outer join loads.
        """
        query = Invitation.objects.filter(token_hash=token_hash).select_related(
            "organization", "invited_by"
        )
        if lock:
            query = query.select_for_update(of=("self",))
        return query.first()

    @staticmethod
    def get_for_email(org_id: uuid.UUID, email: str) -> Invitation | None:
        """Fetch the invitation of *email* (ignoring case) into an organization."""
        return (
            Invitation.objects.filter(organization_id=org_id, email__iexact=email)
            .select_related("invited_by")
            .first()
        )

    @staticmethod
    def create(org_id: uuid.UUID, email: str, terms: InvitationTerms) -> Invitation:
        """Create an invitation of *email* on *terms*."""
        return Invitation.objects.create(
            organization_id=org_id,
            email=email,
            role=terms.role,
            token_hash=terms.token_hash,
            invited_by=terms.invited_by,
            expires_at=terms.expires_at,
        )

    @staticmethod
    def expire_issued_by(org_id: uuid.UUID, user_id: int, at: datetime) -> None:
        """End the links *user_id* issued; other admins can renew them."""
        Invitation.objects.filter(
            organization_id=org_id, invited_by_id=user_id, expires_at__gt=at
        ).update(expires_at=at)

    @staticmethod
    def renew(invitation: Invitation, terms: InvitationTerms) -> Invitation:
        """Give an invitation new terms: a new link, role, inviter and expiry."""
        invitation.role = terms.role
        invitation.token_hash = terms.token_hash
        invitation.invited_by = terms.invited_by
        invitation.expires_at = terms.expires_at
        invitation.save(
            update_fields=["role", "token_hash", "invited_by", "expires_at"]
        )
        return invitation

    @staticmethod
    def delete(invitation: Invitation) -> None:
        """Delete an invitation."""
        invitation.delete()
