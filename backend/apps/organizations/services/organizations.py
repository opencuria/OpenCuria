"""
Service layer for the organizations app.

All business logic for organization management lives here. Other apps check
organizations and memberships through :class:`OrganizationService`; the
repositories are private to this context.
"""

from __future__ import annotations

import enum
import re
import uuid
from datetime import datetime
from typing import Final, TypedDict

import structlog

from apps.accounts.models import User
from apps.organizations.events import publish_organization_created
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.organizations.repositories import MembershipRepository, OrganizationRepository
from common.exceptions import AuthenticationError, ConflictError, NotFoundError

logger = structlog.get_logger(__name__)

MIN_IMAGE_VERSIONS_TO_KEEP = 1
MAX_IMAGE_VERSIONS_TO_KEEP = 20
MIN_AUTO_STOP_MINUTES = 1
MAX_AUTO_STOP_MINUTES = 10080


class Unset(enum.Enum):
    """Marks a policy field that an update leaves unchanged."""

    UNSET = enum.auto()


UNSET: Final = Unset.UNSET


class UserOrganization(TypedDict):
    """An organization of a user together with the user's role in it."""

    id: uuid.UUID
    name: str
    slug: str
    role: str
    workspace_auto_stop_timeout_minutes: int | None
    image_versions_to_keep: int
    created_at: datetime


class OrganizationService:
    """Business logic for organizations and memberships."""

    def __init__(self) -> None:
        self.organizations = OrganizationRepository
        self.memberships = MembershipRepository

    def create_organization(self, *, name: str, user: User) -> Organization:
        """
        Create a new organization and make the user its admin.

        Generates a slug from the name. Raises ConflictError if slug exists.
        """
        slug = self.slug_for(name)

        if self.organizations.get_by_slug(slug):
            raise ConflictError(f"Organization with slug '{slug}' already exists")

        org = self.organizations.create(name=name, slug=slug)

        self.memberships.create(
            user=user,
            organization=org,
            role=MembershipRole.ADMIN,
        )

        publish_organization_created(org)

        logger.info(
            "organization_created",
            organization_id=str(org.id),
            slug=slug,
            admin=user.email,
        )
        return org

    def list_user_organizations(self, user: User) -> list[UserOrganization]:
        """List all organizations a user belongs to, with their role."""
        memberships = self.memberships.list_for_user(user)
        return [
            UserOrganization(
                id=m.organization.id,
                name=m.organization.name,
                slug=m.organization.slug,
                role=m.role,
                workspace_auto_stop_timeout_minutes=(
                    m.organization.workspace_auto_stop_timeout_minutes
                ),
                image_versions_to_keep=m.organization.image_versions_to_keep,
                created_at=m.organization.created_at,
            )
            for m in memberships
        ]

    def get_organization(self, org_id: uuid.UUID | str, user: User) -> Organization:
        """Get an organization by ID. User must be a member."""
        org = self.organizations.get_by_id(uuid.UUID(str(org_id)))
        if org is None:
            raise NotFoundError("Organization", str(org_id))

        membership = self.memberships.get(user=user, organization=org)
        if membership is None:
            raise NotFoundError("Organization", str(org_id))

        return org

    def update_workspace_policy(
        self,
        *,
        org_id: uuid.UUID | str,
        user: User,
        workspace_auto_stop_timeout_minutes: int | Unset | None = UNSET,
        image_versions_to_keep: int | Unset = UNSET,
    ) -> Organization:
        """Update org-wide workspace settings; omitted fields stay unchanged."""
        org = self.require_admin(user, org_id)

        if workspace_auto_stop_timeout_minutes is not UNSET:
            _check_auto_stop_minutes(workspace_auto_stop_timeout_minutes)
            org = self.organizations.update_workspace_auto_stop_timeout(
                org,
                workspace_auto_stop_timeout_minutes,
            )
        if image_versions_to_keep is not UNSET:
            if not (
                MIN_IMAGE_VERSIONS_TO_KEEP
                <= image_versions_to_keep
                <= MAX_IMAGE_VERSIONS_TO_KEEP
            ):
                raise ValueError(
                    "image_versions_to_keep must be between "
                    f"{MIN_IMAGE_VERSIONS_TO_KEEP} and {MAX_IMAGE_VERSIONS_TO_KEEP}"
                )
            org = self.organizations.update_image_versions_to_keep(
                org, image_versions_to_keep
            )
        return org

    def get_user_role(self, user: User, org_id: uuid.UUID | str) -> str | None:
        """Get the user's role in the given organization, or None."""
        org = self.organizations.get_by_id(uuid.UUID(str(org_id)))
        if org is None:
            return None

        membership = self.memberships.get(user=user, organization=org)
        if membership is None:
            return None

        return membership.role

    def require_membership(self, user: User, org_id: uuid.UUID | str) -> Organization:
        """
        Validate that the user is an active member of the organization.

        Returns the Organization. Raises NotFoundError if not a member or if
        the user account is deactivated.
        """
        org = self.organizations.get_by_id(uuid.UUID(str(org_id)))
        if org is None:
            raise NotFoundError("Organization", str(org_id))

        membership = self.memberships.get_active(user=user, organization=org)
        if membership is None:
            raise NotFoundError("Organization", str(org_id))

        return org

    def require_admin(self, user: User, org_id: uuid.UUID | str) -> Organization:
        """
        Validate that the user is an admin of the organization.

        Returns the Organization. Raises appropriate errors.
        """
        org = self.require_membership(user, org_id)

        if not self.memberships.is_admin(user, org):
            raise AuthenticationError("You must be an admin of this organization")

        return org

    def require_organization(self, org_id: uuid.UUID) -> Organization:
        """Return the organization or raise NotFoundError when it is missing."""
        org = self.organizations.get_by_id(org_id)
        if org is None:
            raise NotFoundError("Organization", str(org_id))
        return org

    def get_membership(
        self, user_id: int, org_id: uuid.UUID, *, lock: bool = False
    ) -> Membership | None:
        """Return a membership with its user and organization loaded.

        ``lock`` row-locks the membership inside the caller's transaction so
        authorization rechecks and the writes they guard stay atomic.
        """
        return self.memberships.get_for_user_and_org(user_id, org_id, lock=lock)

    def get_active_membership(
        self, user_id: int, org_id: uuid.UUID, *, lock: bool = False
    ) -> Membership | None:
        """Return the membership only while its user account is active."""
        membership = self.get_membership(user_id, org_id, lock=lock)
        if membership is None or not membership.user.is_active:
            return None
        return membership

    def list_active_members(self, org_id: uuid.UUID) -> list[Membership]:
        """Return the memberships of the organization's active users."""
        return self.memberships.list_active_for_organization(org_id)

    def require_active_membership(
        self, user_id: int, org_id: uuid.UUID, *, lock: bool = False
    ) -> Membership:
        """Return the active membership or raise AuthenticationError."""
        membership = self.get_active_membership(user_id, org_id, lock=lock)
        if membership is None:
            raise AuthenticationError("Active organization membership required")
        return membership

    def ensure_admin_organization(self, *, name: str, user: User) -> Organization:
        """Return the organization named *name* with *user* as an admin.

        It is created (with *user* as its admin) when no organization has the
        slug of *name*.
        """
        organization = self.organizations.get_by_slug(self.slug_for(name))
        if organization is None:
            return self.create_organization(name=name, user=user)
        self.memberships.ensure_admin(user, organization)
        return organization

    @staticmethod
    def slug_for(name: str) -> str:
        """Return the URL-safe slug of an organization name."""
        slug = name.lower().strip()
        slug = re.sub(r"[^\w\s-]", "", slug)
        slug = re.sub(r"[\s_]+", "-", slug)
        slug = re.sub(r"-+", "-", slug)
        return slug.strip("-")


def _check_auto_stop_minutes(minutes: int | None) -> None:
    """Refuse an inactivity timeout outside the supported range (None disables)."""
    if minutes is None:
        return
    if minutes < MIN_AUTO_STOP_MINUTES:
        raise ValueError(
            "workspace_auto_stop_timeout_minutes must be at least "
            f"{MIN_AUTO_STOP_MINUTES}"
        )
    if minutes > MAX_AUTO_STOP_MINUTES:
        raise ValueError(
            "workspace_auto_stop_timeout_minutes must be at most "
            f"{MAX_AUTO_STOP_MINUTES}"
        )
