"""REST API for invited people: open an invitation link, then join.

The link's token travels in request bodies, never in URLs. Checking a link
and creating the invited account are public and rate-limited; accepting with
an existing account needs that account's sign-in (JWT).
"""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import CredentialRateThrottle, JWTAuth, authenticated_user
from apps.accounts.auth_backends import get_auth_backend
from apps.accounts.schemas import TokenOut
from apps.organizations.schemas import (
    InvitationAcceptedOut,
    InvitationLinkIn,
    InvitationPreviewOut,
    InvitationRegisterIn,
    UserOrgOut,
)
from apps.organizations.services.invitations import InvitationService
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    LinkInvalidError,
)

invitation_router = Router(tags=["invitations"])

#: Error responses carry a message and a machine-readable code.
ErrorBody = dict[str, str]


def _error(status: int, exc: LinkInvalidError | ConflictError) -> Status[ErrorBody]:
    return Status(status, {"detail": exc.message, "code": exc.code})


@invitation_router.post(
    "/preview/",
    response={200: InvitationPreviewOut, 404: dict, 429: dict},
    auth=None,
    throttle=CredentialRateThrottle("invitation-preview"),
    summary="Check an invitation link",
)
def preview_invitation(
    request: HttpRequest, payload: InvitationLinkIn
) -> Status[InvitationPreviewOut] | Status[ErrorBody]:
    """Return the organization, address and role a link offers.

    404 ``link_invalid`` for unknown, used, revoked and expired links alike.
    """
    del request  # Ninja passes the request positionally; the token says it all.
    try:
        preview = InvitationService().preview(payload.token)
    except LinkInvalidError as e:
        return _error(404, e)
    return Status(
        200,
        InvitationPreviewOut(
            organization_name=preview.organization_name,
            email=preview.email,
            role="admin" if preview.role == "admin" else "member",
            invited_by=preview.invited_by,
            account_exists=preview.account_exists,
            expires_at=preview.expires_at,
        ),
    )


@invitation_router.post(
    "/register/",
    response={201: TokenOut, 400: dict, 404: dict, 409: dict, 429: dict},
    auth=None,
    throttle=CredentialRateThrottle("invitation-register"),
    summary="Create the invited account and join",
)
def register_invitation(
    request: HttpRequest, payload: InvitationRegisterIn
) -> Status[TokenOut] | Status[ErrorBody]:
    """Create the account of the link's address, join and sign in.

    409 ``account_exists`` when the address has an account: sign in instead.
    """
    try:
        user = InvitationService().register(
            payload.token,
            first_name=payload.first_name,
            last_name=payload.last_name,
            password=payload.password,
        )
    except LinkInvalidError as e:
        return _error(404, e)
    except ConflictError as e:
        return _error(409, e)
    except InvalidRequestError as e:
        return Status(400, {"detail": e.message, "code": e.code})
    tokens = get_auth_backend().generate_tokens(
        user, request.headers.get("User-Agent", "")
    )
    return Status(
        201,
        TokenOut(access_token=tokens.access_token, refresh_token=tokens.refresh_token),
    )


@invitation_router.post(
    "/accept/",
    response={200: InvitationAcceptedOut, 403: dict, 404: dict, 429: dict},
    auth=JWTAuth(),
    throttle=CredentialRateThrottle("invitation-accept"),
    summary="Join through an invitation link",
)
def accept_invitation(
    request: HttpRequest, payload: InvitationLinkIn
) -> Status[InvitationAcceptedOut] | Status[ErrorBody]:
    """Make the signed-in user a member; 403 when the link is for another address."""
    try:
        organization = InvitationService().accept(
            authenticated_user(request), payload.token
        )
    except LinkInvalidError as e:
        return _error(404, e)
    except AuthenticationError as e:
        return Status(403, {"detail": e.message, "code": e.code})
    user = authenticated_user(request)
    role = OrganizationService().get_user_role(user, organization.id) or "member"
    return Status(
        200,
        InvitationAcceptedOut(
            organization=UserOrgOut(
                id=organization.id,
                name=organization.name,
                slug=organization.slug,
                role=role,
                created_at=organization.created_at,
            )
        ),
    )
