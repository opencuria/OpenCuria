"""Organizations with members in a given role, for member and invitation tests."""

from __future__ import annotations

import uuid

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.accounts.models import User
from apps.organizations.models import Membership, MembershipRole, Organization
from tests.apps.accounts.factories import create_user

PASSWORD = "member-password-value"


def create_organization(name: str = "Acme") -> Organization:
    """Create an organization with a unique slug."""
    return Organization.objects.create(
        name=name, slug=f"{name.lower()}-{uuid.uuid4().hex[:8]}"
    )


def add_member(
    organization: Organization,
    email: str,
    role: MembershipRole = MembershipRole.MEMBER,
    *,
    first_name: str = "",
    last_name: str = "",
    is_active: bool = True,
    is_superuser: bool = False,
) -> User:
    """Create a user with a password and make it a member in *role*.

    Superusers are staff as well, like instance admins.
    """
    user = create_user(
        email=email,
        password=PASSWORD,
        first_name=first_name,
        last_name=last_name,
        is_active=is_active,
        is_superuser=is_superuser,
        is_staff=is_superuser,
    )
    Membership.objects.create(user=user, organization=organization, role=role)
    return user


def bearer(user: User) -> dict[str, str]:
    """Sign *user* in and return the JWT header of the new session."""
    tokens = DjangoJWTBackend().generate_tokens(user)
    return {"Authorization": f"Bearer {tokens.access_token}"}
