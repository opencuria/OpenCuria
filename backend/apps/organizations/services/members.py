"""Organization members as their admins see and manage them.

Admins list members, change their roles, remove them and hand them a link to
set a new password. Nobody changes their own membership here, so the admin
who makes a change stays; changes of one organization run one at a time
(its row is locked), so concurrent changes never leave it without an admin.
Removing a membership revokes the member's live access (``pre_delete``
receivers); their workspaces stay with the organization. The invitations and
reset links an admin issued end with their rights.
"""

from __future__ import annotations

import uuid

import structlog
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services.admins import is_instance_admin
from apps.accounts.services.password_reset import (
    ADMIN_LINK_LIFETIME,
    PasswordResetService,
    ResetLink,
)
from apps.organizations.models import Membership, MembershipRole
from apps.organizations.repositories import (
    InvitationRepository,
    MembershipRepository,
    OrganizationRepository,
)
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)

logger = structlog.get_logger(__name__)


def parse_role(value: str) -> MembershipRole:
    """Return the role named *value*.

    Raises:
        InvalidRequestError: No role has this name.
    """
    try:
        return MembershipRole(value)
    except ValueError:
        raise InvalidRequestError("The role must be admin or member.") from None


def may_reset_password(issuer_id: int, target: User) -> bool:
    """Whether the user *issuer_id* may, right now, reset *target*'s password.

    Asked again when a link is used: the issuer may have lost their rights,
    *target* may have joined another organization or become an instance admin.
    """
    memberships = MembershipRepository
    organizations = memberships.organization_ids_of(target.id)
    administered = memberships.administered_organization_ids(issuer_id)
    if not organizations or organizations - administered:
        return False
    issuer = memberships.get_for_user_and_org(issuer_id, next(iter(organizations)))
    return (
        issuer is not None
        and issuer.user.is_active
        and (is_instance_admin(issuer.user) or not is_instance_admin(target))
    )


class MemberService:
    """List and manage the members of an organization (admins only)."""

    def __init__(self) -> None:
        self.organizations = OrganizationRepository
        self.memberships = MembershipRepository
        self.invitations = InvitationRepository
        self.access = OrganizationService()

    def list_members(self, user: User, org_id: uuid.UUID) -> list[Membership]:
        """Return every membership of the organization with its user.

        Raises:
            NotFoundError: The organization is unknown or *user* no member.
            AuthenticationError: *user* is no admin of it.
        """
        self.access.require_admin(user, org_id)
        return self.memberships.list_for_organization(org_id)

    def change_role(
        self, user: User, org_id: uuid.UUID, member_id: int, role: str
    ) -> Membership:
        """Give another member *role*.

        Raises:
            InvalidRequestError: *role* is no role.
            NotFoundError: The organization or member is unknown.
            AuthenticationError: *user* is no admin of the organization.
            ConflictError: *member_id* is *user* (``own_membership``).
        """
        new_role = parse_role(role)
        with transaction.atomic():
            membership = self._other_member(user, org_id, member_id, lock=True)
            if membership.role != new_role.value:
                self.memberships.set_role(membership, new_role)
            if new_role is not MembershipRole.ADMIN:
                self.invitations.expire_issued_by(org_id, member_id, timezone.now())
        logger.info(
            "member_role_changed",
            organization_id=str(org_id),
            member_id=member_id,
            role=new_role.value,
            changed_by=user.id,
        )
        return membership

    def remove(self, user: User, org_id: uuid.UUID, member_id: int) -> None:
        """Remove another member from the organization.

        Raises:
            NotFoundError: The organization or member is unknown.
            AuthenticationError: *user* is no admin of the organization.
            ConflictError: *member_id* is *user* (``own_membership``).
        """
        with transaction.atomic():
            membership = self._other_member(user, org_id, member_id, lock=True)
            self.memberships.delete(membership)
            self.invitations.expire_issued_by(org_id, member_id, timezone.now())
        logger.info(
            "member_removed",
            organization_id=str(org_id),
            member_id=member_id,
            removed_by=user.id,
        )

    def password_reset_link(
        self, user: User, org_id: uuid.UUID, member_id: int
    ) -> ResetLink:
        """Return a link that lets another member set a new password.

        An admin may only reset accounts whose every organization they
        administer, and only instance admins reset instance admins: a link
        hands over the whole account.

        Raises:
            NotFoundError: The organization or member is unknown.
            AuthenticationError: *user* is no admin of the organization or of
                another organization of the member, or the member is an
                instance admin and *user* is not.
            ConflictError: *member_id* is *user* (``own_membership``), the
                account is deactivated (``account_disabled``) or signs in with
                single sign-on only (``password_unavailable``).
        """
        target = self._other_member(user, org_id, member_id, lock=False).user
        if not target.is_active:
            raise ConflictError("This account is deactivated.", code="account_disabled")
        if is_instance_admin(target) and not is_instance_admin(user):
            raise AuthenticationError(
                "Only instance admins can reset an instance admin's password."
            )
        foreign = self.memberships.organization_ids_of(
            target.id
        ) - self.memberships.administered_organization_ids(user.id)
        if foreign:
            raise AuthenticationError(
                "This member also belongs to organizations you do not administer."
            )
        link = PasswordResetService().link(target, ADMIN_LINK_LIFETIME, issuer=user)
        logger.info(
            "password_reset_link_issued",
            organization_id=str(org_id),
            member_id=member_id,
            issued_by=user.id,
        )
        return link

    def _other_member(
        self, user: User, org_id: uuid.UUID, member_id: int, *, lock: bool
    ) -> Membership:
        """Return another member's membership once *user* proved to be an admin.

        ``lock`` row-locks the organization first (inside the caller's
        transaction), so member changes of one organization run one at a time.
        """
        if lock and self.organizations.lock(org_id) is None:
            raise NotFoundError("Organization", str(org_id))
        self.access.require_admin(user, org_id)
        if member_id == user.id:
            raise ConflictError(
                "Another admin has to change your own membership.",
                code="own_membership",
            )
        membership = self.memberships.get_for_user_and_org(member_id, org_id)
        if membership is None:
            raise NotFoundError("Member", str(member_id))
        return membership
