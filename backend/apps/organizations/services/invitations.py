"""Invitations: admins invite an email address into their organization.

Each invitation has one link, which works for seven days, only for its address
and only while the inviter is an admin. The admin copies it; on instances that
send email it also goes out by mail. Whoever opens it signs in with that
address and joins, or creates the account first. Only the SHA-256 hash of a
link's token is stored, so a link is shown once: renewing an invitation
replaces its link.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

import structlog
from django.conf import settings
from django.contrib.auth.base_user import BaseUserManager
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.accounts.services.account import AccountService
from apps.organizations.models import Invitation, MembershipRole, Organization
from apps.organizations.repositories import (
    InvitationRepository,
    InvitationTerms,
    MembershipRepository,
)
from apps.organizations.services.members import parse_role
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    LinkInvalidError,
    NotFoundError,
)
from common.mail import ActionEmail, EmailNotSentError, email_enabled, send_email
from common.utils import generate_api_token, hash_token

logger = structlog.get_logger(__name__)

#: How long an invitation link works.
INVITATION_LIFETIME = timedelta(days=7)


@dataclass(frozen=True)
class IssuedInvitation:
    """An invitation with its new link, shown once, and whether it was mailed."""

    invitation: Invitation
    url: str
    email_sent: bool


@dataclass(frozen=True)
class InvitationPreview:
    """What the person opening a link sees before joining."""

    organization_name: str
    email: str
    role: str
    invited_by: str
    account_exists: bool
    expires_at: datetime


def inviter_name(invitation: Invitation) -> str:
    """Return the inviter's name, else their email, else an empty string."""
    inviter = invitation.invited_by
    if inviter is None:
        return ""
    return inviter.get_full_name().strip() or inviter.email


def _normalized_email(email: str) -> str:
    """Return *email* trimmed with a lowercase domain.

    Raises:
        InvalidRequestError: It is no email address.
    """
    address = BaseUserManager.normalize_email(email.strip())
    try:
        validate_email(address)
    except ValidationError:
        raise InvalidRequestError("Enter a valid email address.") from None
    return address


class InvitationService:
    """Invite people into organizations and let them join through the link."""

    def __init__(self) -> None:
        self.invitations = InvitationRepository
        self.memberships = MembershipRepository
        self.access = OrganizationService()

    # -- Admins ---------------------------------------------------------

    def list_invitations(self, user: User, org_id: uuid.UUID) -> list[Invitation]:
        """Return the organization's open invitations, expired ones included.

        Raises:
            NotFoundError: The organization is unknown or *user* no member.
            AuthenticationError: *user* is no admin of it.
        """
        self.access.require_admin(user, org_id)
        return self.invitations.list_for_organization(org_id)

    def invite(
        self, user: User, org_id: uuid.UUID, email: str, role: str
    ) -> IssuedInvitation:
        """Invite *email* as *role*; an open invitation of it is renewed.

        Raises:
            InvalidRequestError: *email* or *role* is invalid.
            NotFoundError: The organization is unknown or *user* no member.
            AuthenticationError: *user* is no admin of it.
            ConflictError: *email* is a member already (``already_member``).
        """
        address = _normalized_email(email)
        terms_role = parse_role(role)
        with transaction.atomic():
            organization = self.access.require_admin(user, org_id)
            if self.memberships.exists_for_email(org_id, address):
                raise ConflictError(
                    "This person is a member already.", code="already_member"
                )
            token = generate_api_token()
            terms = self._terms(user, terms_role, token)
            existing = self.invitations.get_for_email(org_id, address)
            invitation = (
                self.invitations.renew(existing, terms)
                if existing is not None
                else self.invitations.create(org_id, address, terms)
            )
        return self._issue(user, organization, invitation, token)

    def resend(
        self, user: User, org_id: uuid.UUID, invitation_id: uuid.UUID
    ) -> IssuedInvitation:
        """Give an invitation a new link and expiry and send it again.

        Its previous link stops working.

        Raises:
            NotFoundError: The organization or invitation is unknown.
            AuthenticationError: *user* is no admin of the organization.
        """
        with transaction.atomic():
            organization = self.access.require_admin(user, org_id)
            invitation = self._invitation(org_id, invitation_id)
            token = generate_api_token()
            role = parse_role(invitation.role)
            self.invitations.renew(invitation, self._terms(user, role, token))
        return self._issue(user, organization, invitation, token)

    def revoke(self, user: User, org_id: uuid.UUID, invitation_id: uuid.UUID) -> None:
        """Delete an invitation; its link stops working.

        Raises:
            NotFoundError: The organization or invitation is unknown.
            AuthenticationError: *user* is no admin of the organization.
        """
        self.access.require_admin(user, org_id)
        self.invitations.delete(self._invitation(org_id, invitation_id))
        logger.info(
            "invitation_revoked",
            organization_id=str(org_id),
            invitation_id=str(invitation_id),
            revoked_by=user.id,
        )

    # -- The invited person ---------------------------------------------

    def preview(self, token: str) -> InvitationPreview:
        """Return what a link offers.

        Raises:
            LinkInvalidError: The link is unknown, used, revoked or expired.
        """
        invitation = self._open_invitation(token, lock=False)
        return InvitationPreview(
            organization_name=invitation.organization.name,
            email=invitation.email,
            role=invitation.role,
            invited_by=inviter_name(invitation),
            account_exists=AccountService.account_exists(invitation.email),
            expires_at=invitation.expires_at,
        )

    def accept(self, user: User, token: str) -> Organization:
        """Make the signed-in *user* a member through the link.

        Raises:
            LinkInvalidError: The link is unknown, used, revoked or expired.
            AuthenticationError: The link is for another email address.
        """
        with transaction.atomic():
            invitation = self._open_invitation(token, lock=True)
            if user.email.lower() != invitation.email.lower():
                raise AuthenticationError(
                    f"This invitation is for {invitation.email}. Sign in with "
                    "that address to accept it."
                )
            self._join(user, invitation)
        return invitation.organization

    def register(
        self, token: str, *, first_name: str, last_name: str, password: str
    ) -> User:
        """Create the account of the link's address and make it a member.

        Raises:
            LinkInvalidError: The link is unknown, used, revoked or expired.
            ConflictError: The address has an account (``account_exists``).
            InvalidRequestError: A name is too long or the password breaks the
                password rules.
        """
        with transaction.atomic():
            invitation = self._open_invitation(token, lock=True)
            user = AccountService().create_account(
                email=invitation.email,
                password=password,
                first_name=first_name,
                last_name=last_name,
            )
            self._join(user, invitation)
        return user

    # -- Internals ------------------------------------------------------

    @staticmethod
    def _terms(user: User, role: MembershipRole, token: str) -> InvitationTerms:
        return InvitationTerms(
            role=role,
            token_hash=hash_token(token),
            invited_by=user,
            expires_at=timezone.now() + INVITATION_LIFETIME,
        )

    def _invitation(self, org_id: uuid.UUID, invitation_id: uuid.UUID) -> Invitation:
        invitation = self.invitations.get_for_organization(invitation_id, org_id)
        if invitation is None:
            raise NotFoundError("Invitation", str(invitation_id))
        return invitation

    def _open_invitation(self, token: str, *, lock: bool) -> Invitation:
        invitation = self.invitations.get_by_token_hash(hash_token(token), lock=lock)
        if (
            invitation is None
            or invitation.expires_at <= timezone.now()
            or not self._may_invite(invitation)
        ):
            raise LinkInvalidError
        return invitation

    def _may_invite(self, invitation: Invitation) -> bool:
        """Whether the inviter still is an active admin (or their account is gone).

        Else an admin who lost the role could return through a link of their own.
        """
        inviter = invitation.invited_by
        if inviter is None:
            return True
        membership = self.memberships.get_active(inviter, invitation.organization)
        return membership is not None and membership.role == MembershipRole.ADMIN.value

    def _join(self, user: User, invitation: Invitation) -> None:
        """Add *user* with the invitation's role (unless a member) and use it up."""
        organization = invitation.organization
        if self.memberships.get(user, organization) is None:
            self.memberships.create(
                user=user,
                organization=organization,
                role=parse_role(invitation.role),
            )
        self.invitations.delete(invitation)
        logger.info(
            "invitation_accepted",
            organization_id=str(organization.id),
            user_id=user.id,
        )

    def _issue(
        self,
        user: User,
        organization: Organization,
        invitation: Invitation,
        token: str,
    ) -> IssuedInvitation:
        """Return the link, mailing it first on instances that send email."""
        url = f"{settings.PUBLIC_URL}/invite/{token}"
        email_sent = False
        if email_enabled():
            try:
                send_email(_invitation_email(user, organization, invitation, url))
                email_sent = True
            except EmailNotSentError:
                email_sent = False  # send_email logged it; the admin copies the link.
        logger.info(
            "invitation_issued",
            organization_id=str(organization.id),
            invitation_id=str(invitation.id),
            invited_by=user.id,
            email_sent=email_sent,
        )
        return IssuedInvitation(invitation=invitation, url=url, email_sent=email_sent)


def _invitation_email(
    user: User, organization: Organization, invitation: Invitation, url: str
) -> ActionEmail:
    inviter = user.get_full_name().strip() or user.email
    role = "an admin" if invitation.role == MembershipRole.ADMIN.value else "a member"
    return ActionEmail(
        kind="invitation",
        to=invitation.email,
        subject=f"{inviter} invited you to {organization.name} on OpenCuria",
        paragraphs=(
            f"{inviter} invited you to join {organization.name} on OpenCuria as {role}.",
            (
                "OpenCuria runs AI coding agents in workspaces of their own. "
                "Accept the invitation to sign in or create your account."
            ),
        ),
        action_label=f"Join {organization.name}",
        action_url=url,
        footer=(
            (
                f"The link is for {invitation.email} and works for 7 days. If you "
                "did not expect this invitation, ignore this email."
            ),
        ),
    )
