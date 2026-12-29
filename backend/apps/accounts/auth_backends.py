"""
Pluggable authentication backend abstraction.

Defines an abstract AuthBackend interface that can be swapped between
implementations (e.g. Django-managed JWTs now, Keycloak later) without
changing any consuming code.

The active backend is resolved via AUTH_BACKEND_CLASS in Django settings.
"""

from __future__ import annotations

import functools
import hashlib
import importlib
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt
from django.conf import settings
from django.core.cache import cache
from django.utils.crypto import salted_hmac
from typing_extensions import override

from common.exceptions import AuthenticationError, TooManyAttemptsError

from .models import LoginSession, User
from .repositories import LoginSessionRepository, UserRepository

# ---------------------------------------------------------------------------
# Data containers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TokenPair:
    """Access + refresh token pair returned after login or refresh."""

    access_token: str
    refresh_token: str


@dataclass(frozen=True)
class Authentication:
    """The user a valid access token signs in and the login session it belongs to."""

    user: User
    session_id: uuid.UUID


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
    def authenticate(self, email: str, password: str) -> User:
        """
        Validate credentials and return the User instance.

        Raises AuthenticationError on failure and TooManyAttemptsError while
        the email is locked after repeated failures.
        """

    @abstractmethod
    def generate_tokens(self, user: User, user_agent: str = "") -> TokenPair:
        """Open a login session of *user* and return its token pair.

        *user_agent* names the device in the user's list of sessions.
        """

    @abstractmethod
    def validate_access_token(self, token: str) -> Authentication:
        """
        Validate an access token and return its user and login session.

        Raises AuthenticationError if the token is invalid or expired, or its
        session ended.
        """

    @abstractmethod
    def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """
        Validate a refresh token and return a new pair of the same session.

        Raises AuthenticationError if the refresh token is invalid or expired,
        or its session ended.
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


#: How stale a session's "last used" may get before a request records its use.
SESSION_TOUCH_INTERVAL = timedelta(minutes=5)
#: Stored length of a session's ``User-Agent``.
_USER_AGENT_LENGTH = 512
_SESSION_ENDED = "Session ended. Please sign in again."


class DjangoJWTBackend(AuthBackend):
    """
    JWT auth backend backed by Django's User model and PyJWT.

    Tokens are self-signed with ``jwt_signing_key()`` and name their login
    session (``sid``), which every validation and refresh checks: ending the
    session ends its tokens at once. When migrating to Keycloak, replace this
    class with a KeycloakBackend that validates Keycloak-issued JWTs instead
    of self-issuing them.
    """

    def __init__(self) -> None:
        self._secret = jwt_signing_key()
        self._failed_logins = FailedLogins()
        self._algorithm = "HS256"
        self._access_lifetime = timedelta(
            minutes=settings.JWT_ACCESS_TOKEN_LIFETIME_MINUTES
        )
        self._refresh_lifetime = timedelta(
            days=settings.JWT_REFRESH_TOKEN_LIFETIME_DAYS
        )

    # -- Authenticate -------------------------------------------------

    @override
    def authenticate(self, email: str, password: str) -> User:
        """Validate a local password and reject disabled accounts.

        Unknown emails cost one password hash like known ones, so response
        times do not reveal which accounts exist.
        """
        self._failed_logins.require_allowed(email)
        user = UserRepository.get_by_email(email)
        if user is None:
            UserRepository.hash_dummy_password(password)
        if user is None or not UserRepository.verify_password(user, password):
            self._failed_logins.record_failure(email)
            raise AuthenticationError("Invalid email or password")
        self._failed_logins.reset(email)

        if not user.is_active:
            raise AuthenticationError("Account is disabled")

        return user

    # -- Token generation ---------------------------------------------

    @override
    def generate_tokens(self, user: User, user_agent: str = "") -> TokenPair:
        """Open a session bound to the user's current password.

        Changing the password, by any path, ends every session it opened.
        """
        now = datetime.now(UTC)
        LoginSessionRepository.purge_expired(user, now)
        session = LoginSessionRepository.create(
            user,
            user_agent=user_agent[:_USER_AGENT_LENGTH],
            at=now,
            expires_at=now + self._refresh_lifetime,
        )
        return self._issue(session, now)

    def _issue(self, session: LoginSession, now: datetime) -> TokenPair:
        """Sign a token pair of *session* that is valid from *now*."""
        claims: dict[str, object] = {
            "sub": str(session.user_id),
            "sid": str(session.id),
            "iat": now,
        }
        access_payload: dict[str, object] = {
            **claims,
            "email": session.user.email,
            "type": "access",
            "exp": now + self._access_lifetime,
        }
        refresh_payload: dict[str, object] = {
            **claims,
            "type": "refresh",
            "exp": session.expires_at,
        }

        access_token = jwt.encode(
            access_payload, self._secret, algorithm=self._algorithm
        )
        refresh_token = jwt.encode(
            refresh_payload, self._secret, algorithm=self._algorithm
        )

        return TokenPair(access_token=access_token, refresh_token=refresh_token)

    # -- Token validation ---------------------------------------------

    @override
    def validate_access_token(self, token: str) -> Authentication:
        """Validate a local access JWT and resolve its live session."""
        now = datetime.now(UTC)
        session = self._token_session(token, "access", now)
        if now - session.last_used_at >= SESSION_TOUCH_INTERVAL:
            LoginSessionRepository.touch(session, now)
        return Authentication(user=session.user, session_id=session.id)

    # -- Token refresh ------------------------------------------------

    @override
    def refresh_tokens(self, refresh_token: str) -> TokenPair:
        """Exchange a valid refresh JWT for new tokens of the same session.

        The session lives on for another refresh lifetime.
        """
        now = datetime.now(UTC)
        session = self._token_session(refresh_token, "refresh", now)
        LoginSessionRepository.extend(session, now, now + self._refresh_lifetime)
        return self._issue(session, now)

    def _token_session(
        self, token: str, token_type: str, now: datetime
    ) -> LoginSession:
        """Decode a JWT of *token_type* and return its live session.

        Tokens of ended sessions, and tokens that name none (issued before
        sessions existed), are refused.
        """
        label = token_type.title()
        try:
            # A clock that is set back makes the newest tokens come "from the
            # future". They are this server's own; that must not end sessions.
            payload = jwt.decode(
                token,
                self._secret,
                algorithms=[self._algorithm],
                options={"verify_iat": False},
            )
        except jwt.ExpiredSignatureError:
            raise AuthenticationError(f"{label} token has expired") from None
        except jwt.InvalidTokenError:
            raise AuthenticationError(f"Invalid {token_type} token") from None

        if payload.get("type") != token_type:
            raise AuthenticationError("Invalid token type")

        user_id = payload.get("sub")
        if not user_id:
            raise AuthenticationError("Invalid token payload")

        try:
            session_id = uuid.UUID(str(payload.get("sid", "")))
        except ValueError:
            raise AuthenticationError(_SESSION_ENDED) from None
        session = LoginSessionRepository.get_with_user(session_id)
        if session is None or str(session.user_id) != str(user_id):
            raise AuthenticationError(_SESSION_ENDED)

        if not session.user.is_active:
            raise AuthenticationError("Account is disabled")

        if not session.is_live(now):
            raise AuthenticationError(_SESSION_ENDED)

        return session


# ---------------------------------------------------------------------------
# Backend resolution
# ---------------------------------------------------------------------------


@functools.cache
def get_auth_backend() -> AuthBackend:
    """
    Return the configured AuthBackend singleton.

    Reads AUTH_BACKEND_CLASS from settings (default: DjangoJWTBackend).
    """
    backend_path: str = getattr(
        settings,
        "AUTH_BACKEND_CLASS",
        "apps.accounts.auth_backends.DjangoJWTBackend",
    )

    module_path, class_name = backend_path.rsplit(".", 1)
    module = importlib.import_module(module_path)
    backend_cls: type[AuthBackend] = getattr(module, class_name)
    return backend_cls()
