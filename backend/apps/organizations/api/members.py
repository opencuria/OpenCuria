"""REST API for admins: an organization's members and invitations.

Signed-in admins only (JWT): API keys never manage who may sign in.
"""

from __future__ import annotations

import uuid

from django.http import HttpRequest
from django.utils import timezone
from ninja import Router, Status

from apps.accounts.api_auth import JWTAuth, authenticated_user
from apps.accounts.services.account import has_password
from apps.organizations.models import Invitation, Membership
from apps.organizations.schemas import (
    InvitationCreateIn,
    InvitationOut,
    IssuedInvitationOut,
    MemberOut,
    MemberRoleIn,
    PasswordResetLinkOut,
)
from apps.organizations.services.invitations import (
    InvitationService,
    IssuedInvitation,
    inviter_name,
)
from apps.organizations.services.members import MemberService
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    ServiceError,
)

member_router = Router(tags=["organizations"], auth=JWTAuth())

#: Error responses carry a message and a machine-readable code.
ErrorBody = dict[str, str]


def _error(exc: ServiceError) -> Status[ErrorBody]:
    """Answer a service error: 404 unknown, 403 no admin, 409 conflict."""
    status = 400
    if isinstance(exc, NotFoundError):
        status = 404
    elif isinstance(exc, AuthenticationError):
        status = 403
    elif isinstance(exc, ConflictError):
        status = 409
    return Status(status, {"detail": exc.message, "code": exc.code})


def _member_out(membership: Membership) -> MemberOut:
    user = membership.user
    return MemberOut(
        user_id=user.id,
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        role="admin" if membership.role == "admin" else "member",
        is_active=user.is_active,
        has_password=has_password(user),
        joined_at=membership.created_at,
    )


def _invitation_fields(invitation: Invitation) -> InvitationOut:
    return InvitationOut(
        id=invitation.id,
        email=invitation.email,
        role="admin" if invitation.role == "admin" else "member",
        invited_by=inviter_name(invitation),
        created_at=invitation.created_at,
        expires_at=invitation.expires_at,
        expired=invitation.expires_at <= timezone.now(),
    )


def _issued_out(issued: IssuedInvitation) -> IssuedInvitationOut:
    return IssuedInvitationOut(
        **_invitation_fields(issued.invitation).model_dump(),
        url=issued.url,
        email_sent=issued.email_sent,
    )


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------


@member_router.get(
    "/{org_id}/members/",
    response={200: list[MemberOut], 403: dict, 404: dict},
    summary="List members",
)
def list_members(
    request: HttpRequest, org_id: uuid.UUID
) -> Status[list[MemberOut]] | Status[ErrorBody]:
    """Return every member of the organization with their role."""
    try:
        memberships = MemberService().list_members(authenticated_user(request), org_id)
    except ServiceError as e:
        return _error(e)
    return Status(200, [_member_out(m) for m in memberships])


@member_router.patch(
    "/{org_id}/members/{user_id}/",
    response={200: MemberOut, 400: dict, 403: dict, 404: dict, 409: dict},
    summary="Change a member's role",
)
def change_member_role(
    request: HttpRequest, org_id: uuid.UUID, user_id: int, payload: MemberRoleIn
) -> Status[MemberOut] | Status[ErrorBody]:
    """Make another member an admin or a member; 409 for one's own membership."""
    try:
        membership = MemberService().change_role(
            authenticated_user(request), org_id, user_id, payload.role
        )
    except ServiceError as e:
        return _error(e)
    return Status(200, _member_out(membership))


@member_router.delete(
    "/{org_id}/members/{user_id}/",
    response={204: None, 403: dict, 404: dict, 409: dict},
    summary="Remove a member",
)
def remove_member(
    request: HttpRequest, org_id: uuid.UUID, user_id: int
) -> Status[None] | Status[ErrorBody]:
    """Remove another member; their live access ends, their workspaces stay."""
    try:
        MemberService().remove(authenticated_user(request), org_id, user_id)
    except ServiceError as e:
        return _error(e)
    return Status(204, None)


@member_router.post(
    "/{org_id}/members/{user_id}/password-reset-link/",
    response={200: PasswordResetLinkOut, 403: dict, 404: dict, 409: dict},
    summary="Create a password reset link for a member",
)
def create_password_reset_link(
    request: HttpRequest, org_id: uuid.UUID, user_id: int
) -> Status[PasswordResetLinkOut] | Status[ErrorBody]:
    """Return a link, valid for a day, that lets the member set a new password.

    Only for members whose every organization the admin administers.
    """
    try:
        link = MemberService().password_reset_link(
            authenticated_user(request), org_id, user_id
        )
    except ServiceError as e:
        return _error(e)
    return Status(200, PasswordResetLinkOut(url=link.url, expires_at=link.expires_at))


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


@member_router.get(
    "/{org_id}/invitations/",
    response={200: list[InvitationOut], 403: dict, 404: dict},
    summary="List invitations",
)
def list_invitations(
    request: HttpRequest, org_id: uuid.UUID
) -> Status[list[InvitationOut]] | Status[ErrorBody]:
    """Return the open invitations, expired ones included, newest first."""
    try:
        invitations = InvitationService().list_invitations(
            authenticated_user(request), org_id
        )
    except ServiceError as e:
        return _error(e)
    return Status(200, [_invitation_fields(i) for i in invitations])


@member_router.post(
    "/{org_id}/invitations/",
    response={201: IssuedInvitationOut, 400: dict, 403: dict, 404: dict, 409: dict},
    summary="Invite someone by email",
)
def create_invitation(
    request: HttpRequest, org_id: uuid.UUID, payload: InvitationCreateIn
) -> Status[IssuedInvitationOut] | Status[ErrorBody]:
    """Invite an address; its link is returned once and mailed if email is on.

    An open invitation of the address gets the new role and a new link.
    """
    try:
        issued = InvitationService().invite(
            authenticated_user(request), org_id, payload.email, payload.role
        )
    except ServiceError as e:
        return _error(e)
    return Status(201, _issued_out(issued))


@member_router.post(
    "/{org_id}/invitations/{invitation_id}/resend/",
    response={200: IssuedInvitationOut, 403: dict, 404: dict},
    summary="Renew an invitation's link",
)
def resend_invitation(
    request: HttpRequest, org_id: uuid.UUID, invitation_id: uuid.UUID
) -> Status[IssuedInvitationOut] | Status[ErrorBody]:
    """Give the invitation a new link for 7 days and mail it again if email is on.

    The previous link stops working.
    """
    try:
        issued = InvitationService().resend(
            authenticated_user(request), org_id, invitation_id
        )
    except ServiceError as e:
        return _error(e)
    return Status(200, _issued_out(issued))


@member_router.delete(
    "/{org_id}/invitations/{invitation_id}/",
    response={204: None, 403: dict, 404: dict},
    summary="Revoke an invitation",
)
def revoke_invitation(
    request: HttpRequest, org_id: uuid.UUID, invitation_id: uuid.UUID
) -> Status[None] | Status[ErrorBody]:
    """Delete the invitation; its link stops working."""
    try:
        InvitationService().revoke(authenticated_user(request), org_id, invitation_id)
    except ServiceError as e:
        return _error(e)
    return Status(204, None)
