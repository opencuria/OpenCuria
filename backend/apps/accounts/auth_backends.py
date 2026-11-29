"""
Pluggable authentication backend abstraction.

Defines an abstract AuthBackend interface that can be swapped between
implementations (e.g. Django-managed JWTs now, Keycloak later) without
changing any consuming code.

The active backend is resolved via AUTH_BACKEND_CLASS in Django settings.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import salted_hmac

from common.exceptions import AuthenticationError, TooManyAttemptsError

from .models import User
from .repositories import UserRepository

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TokenPair:
    """Access + refresh token pair returned after login or refresh."""

    access_token: str
    refresh_token: str


# ---------------------------------------------------------------------------
# Abstract backend
# ---------------------------------------------------------------------------


class AuthBackend(ABC):
    """
    Abstract authentication backend.

    Implementations must provide credential validation and JWT token management.
    To swap the entire auth system (e.g. to Keycloak), implement a new subclass
    and update the AUTH_BACKEND_CLASS setting.
    """

    @abstractmethod
    def authenticate(self, email: str, password: str):
        """
        Validate credentials and return the User instance.

        Raises AuthenticationError on failure and TooManyAttemptsError while
        the email is locked after repeated failures.
        """

    @abstractmethod
    def generate_tokens(self, user) -> TokenPair:
        """Generate an access/refresh token pair for the given user."""

    @abstractmethod
    def validate_access_token(self, token: str):
        """
        Validate an access token and return the associated User.

        Raises AuthenticationError if the token is invalid or expired.
        """

    @abstractmethod
    def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """
        Validate a refresh token and return a new token pair.

        Raises AuthenticationError if the refresh token is invalid or expired.
        """


# ---------------------------------------------------------------------------
# Django JWT implementation
# ---------------------------------------------------------------------------


def jwt_signing_key() -> bytes:
    """Return the HS256 key of local JWTs, derived from ``SECRET_KEY`` for JWTs only.

    No other feature signs with this key, so a MAC from another feature (desktop
    cookies, permission scopes) can never be a valid token signature.
    """
    return salted_hmac(
        "opencuria.accounts.jwt-signing-key", "", algorithm="sha256"
    ).digest()


class FailedLogins:
    """Failed password logins per email, shared by all processes through the cache.

    After ``LIMIT`` failures within ``WINDOW_SECONDS`` of the first one, the email
    is locked until the window ends; a successful login resets it.
    """

    LIMIT = 10
    WINDOW_SECONDS = 15 * 60

    @staticmethod
    def _key(email: str) -> str:
        normalized = email.strip().lower().encode("utf-8")
        return f"accounts:failed-logins:{hashlib.sha256(normalized).hexdigest()}"

    def require_allowed(self, email: str) -> None:
        """Raise ``TooManyAttemptsError`` while *email* is locked."""
        if cache.get(self._key(email), 0) >= self.LIMIT:
            raise TooManyAttemptsError()

    def record_failure(self, email: str) -> None:
        """Count one failure; the window starts with the first one."""
        key = self._key(email)
        cache.add(key, 0, self.WINDOW_SECONDS)
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, self.WINDOW_SECONDS)

    def reset(self, email: str) -> None:
        """Forget the failures of *email* after a successful login."""
        cache.delete(self._key(email))


class DjangoJWTBackend(AuthBackend):
    """
    JWT auth backend backed by Django's User model and PyJWT.

    Tokens are self-signed with ``jwt_signing_key()``. When migrating to
    Keycloak, replace this class with a KeycloakBackend that validates
    Keycloak-issued JWTs instead of self-issuing them.
    """

    def __init__(self) -> None:
        self._secret = jwt_signing_key()
        self._failed_logins = FailedLogins()
        self._algorithm = "HS256"
        self._access_lifetime = timedelta(
            minutes=getattr(settings, "JWT_ACCESS_TOKEN_LIFETIME_MINUTES", 30),
        )
        self._refresh_lifetime = timedelta(
            days=getattr(settings, "JWT_REFRESH_TOKEN_LIFETIME_DAYS", 7),
        )

    # -- Authenticate -------------------------------------------------

    def authenticate(self, email: str, password: str) -> User:
        """Validate a local password and reject disabled accounts.

        Unknown emails cost one password hash like known ones, so response
        times do not reveal which accounts exist.
        """
        self._failed_logins.require_allowed(email)
        user = UserRepository.get_by_email(email)
        if user is None:
            UserRepository.hash_dummy_password(password)
            verified = False
        else:
            verified = UserRepository.verify_password(user, password)
        if not verified:
            self._failed_logins.record_failure(email)
            raise AuthenticationError("Invalid email or password")
        self._failed_logins.reset(email)

        if not user.is_active:
            raise AuthenticationError("Account is disabled")

        return user

    # -- Token generation ---------------------------------------------

    def generate_tokens(self, user) -> TokenPair:
        now = datetime.now(timezone.utc)

        access_payload = {
            "sub": str(user.id),
            "email": user.email,
            "type": "access",
            "iat": now,
            "exp": now + self._access_lifetime,
        }

        refresh_payload = {
            "sub": str(user.id),
            "type": "refresh",
            "iat": now,
            "exp": now + self._refresh_lifetime,
        }

        access_token = jwt.encode(
            access_payload, self._secret, algorithm=self._algorithm
        )
        refresh_token = jwt.encode(
            refresh_payload, self._secret, algorithm=self._algorithm
        )

        return TokenPair(access_token=access_token, refresh_token=refresh_token)

    # -- Token validation ---------------------------------------------

    def validate_access_token(self, token: str) -> User:
        """Validate a local access JWT and resolve its active account."""
        try:
            payload = jwt.decode(token, self._secret, algorithms=[self._algorithm])
        except jwt.ExpiredSignatureError:
            raise AuthenticationError("Access token has expired")
        except jwt.InvalidTokenError:
            raise AuthenticationError("Invalid access token")

        if payload.get("type") != "access":
            raise AuthenticationError("Invalid token type")

        user_id = payload.get("sub")
        if not user_id:
            raise AuthenticationError("Invalid token payload")

        try:
            user = UserRepository.get_by_id(int(user_id))
        except ValueError:
            raise AuthenticationError("User not found")
        if user is None:
            raise AuthenticationError("User not found")

        if not user.is_active:
            raise AuthenticationError("Account is disabled")

        return user

    # -- Token refresh ------------------------------------------------

    def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """Exchange a valid refresh JWT for tokens of its active account."""
        try:
            payload = jwt.decode(
                refresh_token, self._secret, algorithms=[self._algorithm]
            )
        except jwt.ExpiredSignatureError:
            raise AuthenticationError("Refresh token has expired")
        except jwt.InvalidTokenError:
            raise AuthenticationError("Invalid refresh token")

        if payload.get("type") != "refresh":
            raise AuthenticationError("Invalid token type")

        user_id = payload.get("sub")
        if not user_id:
            raise AuthenticationError("Invalid token payload")

        try:
            user = UserRepository.get_by_id(int(user_id))
        except ValueError:
            raise AuthenticationError("User not found")
        if user is None:
            raise AuthenticationError("User not found")

        if not user.is_active:
            raise AuthenticationError("Account is disabled")

        return self.generate_tokens(user)


# ---------------------------------------------------------------------------
# Backend resolution
# ---------------------------------------------------------------------------

_backend_instance: AuthBackend | None = None


def get_auth_backend() -> AuthBackend:
    """
    Return the configured AuthBackend singleton.

    Reads AUTH_BACKEND_CLASS from settings (default: DjangoJWTBackend).
    """
    global _backend_instance
    if _backend_instance is not None:
        return _backend_instance

    backend_path = getattr(
        settings,
        "AUTH_BACKEND_CLASS",
        "apps.accounts.auth_backends.DjangoJWTBackend",
    )

    module_path, class_name = backend_path.rsplit(".", 1)
    module = importlib.import_module(module_path)
    backend_cls = getattr(module, class_name)

    _backend_instance = backend_cls()
    return _backend_instance
