"""Membership-aware profile presentation at the existing authentication URL.

Organizations compose account identity with memberships; accounts never
depends on organizations. The URL composition root mounts this router at
``/auth/`` alongside the account authentication routes.
"""

from __future__ import annotations

from django.http import HttpRequest
from ninja import Router, Status

from apps.accounts.api_auth import JWTAuth, authenticated_user
from apps.accounts.models import User
from apps.accounts.schemas import ProfileUpdateIn
from apps.accounts.services.account import AccountService, has_password
from apps.accounts.services.admins import is_instance_admin
from apps.organizations.schemas import UserOrgOut, UserWithOrgsOut
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import InvalidRequestError
from common.schemas import ErrorOut

member_profile_router = Router(tags=["auth"])


def _profile(user: User) -> UserWithOrgsOut:
    """Return the profile of *user* with their organization memberships."""
    org_list = OrganizationService().list_user_organizations(user)
    return UserWithOrgsOut(
        id=user.id,
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        is_instance_admin=is_instance_admin(user),
        has_password=has_password(user),
        organizations=[
            UserOrgOut(
                id=o["id"],
                name=o["name"],
                slug=o["slug"],
                role=o["role"],
                created_at=o["created_at"],
            )
            for o in org_list
        ],
    )


@member_profile_router.get(
    "/me/",
    response=UserWithOrgsOut,
    summary="Get current user",
    # Keep the published OpenAPI identifier independent of the module move.
    operation_id="apps_accounts_api_me",
)
def me(request: HttpRequest) -> UserWithOrgsOut:
    """Return the authenticated user's profile with organization memberships."""
    return _profile(authenticated_user(request))


@member_profile_router.patch(
    "/me/",
    response={200: UserWithOrgsOut, 400: ErrorOut},
    auth=JWTAuth(),
    summary="Update own profile",
)
def update_me(
    request: HttpRequest, payload: ProfileUpdateIn
) -> Status[UserWithOrgsOut] | Status[ErrorOut]:
    """Rename the signed-in user; the email address stays fixed."""
    try:
        user = AccountService().update_profile(
            authenticated_user(request),
            first_name=payload.first_name,
            last_name=payload.last_name,
        )
    except InvalidRequestError as exc:
        return Status(400, ErrorOut(detail=exc.message, code=exc.code))
    return Status(200, _profile(user))
