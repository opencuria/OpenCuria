"""
Repository layer for the accounts app.

Encapsulates all database queries and writes for users, login sessions, SSO
identities and API keys.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from django.contrib.auth.hashers import make_password
from django.db.models import Q, QuerySet
from django.utils import timezone

from .models import APIKey, LoginSession, SsoIdentity, User


class UserRepository:
    """Local user persistence shared by password/JWT and SSO authentication."""

    @staticmethod
    def get_by_email(email: str) -> User | None:
        """Fetch a user by exact email, including disabled accounts."""
        try:
            return User.objects.get(email=email)
        except User.DoesNotExist:
            return None

    @staticmethod
    def find_by_email(email: str) -> User | None:
        """Fetch the user whose email matches ignoring case, disabled ones too."""
        return User.objects.filter(email__iexact=email).order_by("id").first()

    @staticmethod
    def get_by_id(user_id: int) -> User | None:
        """Fetch a user by primary key, including disabled accounts."""
        try:
            return User.objects.get(id=user_id)
        except User.DoesNotExist:
            return None

    @staticmethod
    def verify_password(user: User, password: str) -> bool:
        """Check a password, persisting Django's hash upgrade when needed."""
        return user.check_password(password)

    @staticmethod
    def hash_dummy_password(password: str) -> None:
        """Spend one password hash so unknown emails cost as much as known ones."""
        make_password(password)

    @staticmethod
    def create_with_password(email: str, password: str, **profile: str) -> User:
        """Insert an account that signs in with *password*.

        Raises:
            IntegrityError: An account with *email* exists.
        """
        return User.objects.create_user(email=email, password=password, **profile)

    @staticmethod
    def create_without_password(email: str, **profile: str) -> User:
        """Insert an account that can only sign in through an external identity."""
        return User.objects.create_user(email=email, password=None, **profile)

    @staticmethod
    def ensure_superuser(email: str, password: str) -> User:
        """Return the user with *email* as staff and superuser.

        A new user is created with *password*; an existing one gets it when it
        is not empty.
        """
        user, created = User.objects.get_or_create(
            email=email,
            defaults={"username": email, "is_staff": True, "is_superuser": True},
        )
        if created:
            user.set_password(password)
            user.save(update_fields=["password"])
            return user
        updated: list[str] = []
        if not user.is_staff:
            user.is_staff = True
            updated.append("is_staff")
        if not user.is_superuser:
            user.is_superuser = True
            updated.append("is_superuser")
        if password:
            user.set_password(password)
            updated.append("password")
        if updated:
            user.save(update_fields=updated)
        return user

    @staticmethod
    def list_active_superusers() -> list[User]:
        """Return the active superusers."""
        return list(User.objects.filter(is_active=True, is_superuser=True))

    @staticmethod
    def update_profile(user: User, **fields: str) -> User:
        """Persist only the supplied profile changes."""
        for field, value in fields.items():
            setattr(user, field, value)
        if fields:
            user.save(update_fields=list(fields))
        return user

    @staticmethod
    def set_password(user: User, password: str) -> User:
        """Hash and persist a new password."""
        user.set_password(password)
        user.save(update_fields=["password"])
        return user


class LoginSessionRepository:
    """Persistence of login sessions."""

    @staticmethod
    def create(
        user: User, *, user_agent: str, at: datetime, expires_at: datetime
    ) -> LoginSession:
        """Open a session of *user*, bound to the password it signed in with."""
        return LoginSession.objects.create(
            user=user,
            user_agent=user_agent,
            auth_hash=user.get_session_auth_hash(),
            last_used_at=at,
            expires_at=expires_at,
        )

    @staticmethod
    def get_with_user(session_id: uuid.UUID) -> LoginSession | None:
        """Fetch a session and its user in one query, including ended ones."""
        return LoginSession.objects.select_related("user").filter(id=session_id).first()

    @staticmethod
    def list_open(user: User, at: datetime) -> list[LoginSession]:
        """Return the unrevoked, unexpired sessions of *user*, recent use first."""
        return list(
            LoginSession.objects.select_related("user")
            .filter(user=user, revoked_at__isnull=True, expires_at__gt=at)
            .order_by("-last_used_at", "-created_at")
        )

    @staticmethod
    def touch(session: LoginSession, at: datetime) -> None:
        """Record that the session was just used."""
        session.last_used_at = at
        session.save(update_fields=["last_used_at"])

    @staticmethod
    def extend(session: LoginSession, at: datetime, expires_at: datetime) -> None:
        """Record a token refresh: used now, alive until *expires_at*."""
        session.last_used_at = at
        session.expires_at = expires_at
        session.save(update_fields=["last_used_at", "expires_at"])

    @staticmethod
    def revoke(
        user: User, at: datetime, session_id: uuid.UUID | None = None
    ) -> list[uuid.UUID]:
        """End one open session of *user*, or all of them without *session_id*.

        Returns the IDs of the sessions this call ended.
        """
        sessions = LoginSession.objects.filter(
            user=user, revoked_at__isnull=True, expires_at__gt=at
        )
        if session_id is not None:
            sessions = sessions.filter(id=session_id)
        ended = list(sessions.values_list("id", flat=True))
        LoginSession.objects.filter(id__in=ended).update(revoked_at=at)
        return ended

    @staticmethod
    def purge_expired(user: User, at: datetime) -> None:
        """Delete the sessions of *user* that expired; nothing can use them."""
        LoginSession.objects.filter(user=user, expires_at__lte=at).delete()


class SsoIdentityRepository:
    """Bindings of external OIDC identities to local accounts."""

    @staticmethod
    def get_user(issuer: str, subject: str) -> User | None:
        """Return the account bound to an identity, including disabled ones."""
        identity = (
            SsoIdentity.objects.select_related("user")
            .filter(issuer=issuer, subject=subject)
            .first()
        )
        return identity.user if identity else None

    @staticmethod
    def exists_for_user(user: User) -> bool:
        """Return whether any external identity is already bound to *user*."""
        return SsoIdentity.objects.filter(user=user).exists()

    @staticmethod
    def create(*, user: User, issuer: str, subject: str) -> SsoIdentity:
        """Bind an identity to *user*; the pair (issuer, subject) is unique."""
        return SsoIdentity.objects.create(user=user, issuer=issuer, subject=subject)


@dataclass(frozen=True)
class NewAPIKey:
    """Fields of a key to insert; the token is already hashed."""

    user: User
    name: str
    key_hash: str
    key_prefix: str
    expires_at: datetime | None
    permissions: list[str]


class APIKeyRepository:
    """Data access for APIKey records."""

    @staticmethod
    def list_for_user(user: User) -> QuerySet[APIKey]:
        """Return all keys of a user, newest first."""
        return APIKey.objects.filter(user=user).order_by("-created_at")

    @staticmethod
    def get_for_user(key_id: uuid.UUID, user: User) -> APIKey | None:
        """Fetch one key owned by *user*."""
        return APIKey.objects.filter(id=key_id, user=user).first()

    @staticmethod
    def get_active_by_hash(key_hash: str) -> APIKey | None:
        """Fetch an active key of an active user by token hash.

        Deactivating a user is the offboarding mechanism, so it must revoke
        every key the user created as well.
        """
        return (
            APIKey.objects.select_related("user")
            .filter(key_hash=key_hash, is_active=True, user__is_active=True)
            .first()
        )

    @staticmethod
    def create(new_key: NewAPIKey) -> APIKey:
        """Create a new key from an already hashed token."""
        return APIKey.objects.create(
            user=new_key.user,
            name=new_key.name,
            key_hash=new_key.key_hash,
            key_prefix=new_key.key_prefix,
            expires_at=new_key.expires_at,
            permissions=new_key.permissions,
        )

    @staticmethod
    def update_permissions(api_key: APIKey, permissions: list[str]) -> APIKey:
        """Persist a new permission allowlist."""
        api_key.permissions = permissions
        api_key.save(update_fields=["permissions"])
        return api_key

    @staticmethod
    def deactivate(api_key: APIKey) -> APIKey:
        """Revoke a key."""
        api_key.is_active = False
        api_key.save(update_fields=["is_active"])
        return api_key

    @staticmethod
    def deactivate_all(user: User) -> None:
        """Revoke every key of *user*."""
        APIKey.objects.filter(user=user, is_active=True).update(is_active=False)

    @staticmethod
    def is_active_for_user(key_id: uuid.UUID, user_id: int) -> bool:
        """Whether *user_id* owns an active, unexpired key *key_id* and is active."""
        now = timezone.now()
        return (
            APIKey.objects.filter(
                id=key_id, user_id=user_id, is_active=True, user__is_active=True
            )
            .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))
            .exists()
        )

    @staticmethod
    def touch_last_used(api_key: APIKey) -> APIKey:
        """Record that a key was just used to authenticate."""
        api_key.last_used_at = timezone.now()
        api_key.save(update_fields=["last_used_at"])
        return api_key
