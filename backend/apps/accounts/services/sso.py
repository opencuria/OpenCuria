"""Optional external SSO integration (Keycloak-compatible OIDC)."""

from __future__ import annotations

from dataclasses import dataclass

import jwt
import structlog
from django.conf import settings
from django.db import IntegrityError, transaction
from pydantic import JsonValue

from apps.accounts.models import User
from apps.accounts.repositories import SsoIdentityRepository, UserRepository
from apps.accounts.services import sso_transport
from common.exceptions import AuthenticationError
from common.json_values import parse_json

logger = structlog.get_logger(__name__)

#: The claims of a verified ID token.
Claims = dict[str, JsonValue]


def _claim_text(claims: Claims, key: str) -> str:
    """Return a text claim, or "" when it is missing or not text."""
    value = claims.get(key)
    return value if isinstance(value, str) else ""


@dataclass(frozen=True)
class SsoProviderConfig:
    """Normalized SSO provider configuration."""

    enabled: bool
    provider: str
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    client_id: str
    scope: str


def get_sso_provider_config() -> SsoProviderConfig | None:
    """Return provider configuration when SSO is fully configured and enabled."""
    if not getattr(settings, "SSO_ENABLED", False):
        return None

    provider = getattr(settings, "SSO_PROVIDER", "keycloak")
    if provider != "keycloak":
        return None

    base_url = getattr(settings, "SSO_KEYCLOAK_BASE_URL", "")
    realm = getattr(settings, "SSO_KEYCLOAK_REALM", "")
    client_id = getattr(settings, "SSO_KEYCLOAK_CLIENT_ID", "")
    scope = getattr(settings, "SSO_KEYCLOAK_SCOPE", "openid email profile")

    if not (base_url and realm and client_id):
        return None

    issuer = f"{base_url}/realms/{realm}"
    return SsoProviderConfig(
        enabled=True,
        provider="keycloak",
        issuer=issuer,
        authorization_endpoint=f"{issuer}/protocol/openid-connect/auth",
        token_endpoint=f"{issuer}/protocol/openid-connect/token",
        jwks_uri=f"{issuer}/protocol/openid-connect/certs",
        client_id=client_id,
        scope=scope,
    )


class KeycloakSsoService:
    """Exchanges auth codes and provisions local users from OIDC claims."""

    def __init__(self, config: SsoProviderConfig | None = None) -> None:
        resolved = config or get_sso_provider_config()
        if resolved is None:
            raise AuthenticationError("SSO is not enabled or not configured")
        self._config: SsoProviderConfig = resolved

    @property
    def config(self) -> SsoProviderConfig:
        """Expose immutable provider config."""
        return self._config

    def exchange_code_for_user(self, *, code: str, redirect_uri: str) -> User:
        """Exchange OIDC authorization code and return a local user."""
        id_token = self._exchange_code_for_id_token(
            code=code, redirect_uri=redirect_uri
        )
        claims = self._validate_id_token(id_token)
        return self._get_or_create_user(claims)

    def _exchange_code_for_id_token(self, *, code: str, redirect_uri: str) -> str:
        payload = {
            "grant_type": "authorization_code",
            "client_id": self.config.client_id,
            "code": code,
            "redirect_uri": redirect_uri,
        }

        client_secret = getattr(settings, "SSO_KEYCLOAK_CLIENT_SECRET", "")
        if client_secret:
            payload["client_secret"] = client_secret

        try:
            response = sso_transport.post_form(self.config.token_endpoint, payload)
        except sso_transport.SsoProviderUnreachableError as exc:
            logger.warning(
                "sso_code_exchange_unreachable", exc_info=exc, secret_safe=True
            )
            raise AuthenticationError("SSO provider is unreachable") from None
        # Redirects are never followed: a 3xx is no token answer either.
        if response.status_code >= 300:
            logger.warning(
                "sso_code_exchange_failed",
                status=response.status_code,
                body=response.body.decode("utf-8", errors="replace"),
            )
            raise AuthenticationError("SSO code exchange failed")

        try:
            token_payload: JsonValue = parse_json(response.body)
        except ValueError:
            raise AuthenticationError(
                "SSO response did not include an ID token"
            ) from None
        id_token = (
            token_payload.get("id_token") if isinstance(token_payload, dict) else None
        )
        if not id_token:
            raise AuthenticationError("SSO response did not include an ID token")
        return str(id_token)

    def _validate_id_token(self, id_token: str) -> Claims:
        try:
            jwk_client = jwt.PyJWKClient(self.config.jwks_uri)
            signing_key = jwk_client.get_signing_key_from_jwt(id_token)
            payload: Claims = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self.config.client_id,
                issuer=self.config.issuer,
            )
        except jwt.PyJWTError as exc:
            logger.warning("sso_id_token_invalid", error_type=type(exc).__name__)
            raise AuthenticationError("Invalid SSO token") from None

        return payload

    def _get_or_create_user(self, claims: Claims) -> User:
        """Resolve the account bound to ``(iss, sub)``, linking it on first use.

        The ``email`` claim is user-editable at many IdPs, so it only selects
        an account for the first binding, and only when the IdP verified it.
        """
        issuer = _claim_text(claims, "iss") or self.config.issuer
        subject = _claim_text(claims, "sub")
        if not subject:
            raise AuthenticationError("SSO token did not include a subject claim")

        user = SsoIdentityRepository.get_user(issuer, subject)
        if user is None:
            user = self._bind_identity(issuer, subject, claims)
        if not user.is_active:
            raise AuthenticationError("Account is disabled")

        updates: dict[str, str] = {}
        first_name = _claim_text(claims, "given_name")
        last_name = _claim_text(claims, "family_name")
        if first_name and user.first_name != first_name:
            updates["first_name"] = first_name
        if last_name and user.last_name != last_name:
            updates["last_name"] = last_name
        if updates:
            UserRepository.update_profile(user, **updates)
        return user

    @staticmethod
    def _bind_identity(issuer: str, subject: str, claims: Claims) -> User:
        """Bind a new identity to a new or SSO-only account with its email."""
        email = _claim_text(claims, "email")
        if not email:
            raise AuthenticationError("SSO token did not include an email claim")
        if claims.get("email_verified") is not True:
            raise AuthenticationError("SSO account email is not verified")

        try:
            with transaction.atomic():
                user = UserRepository.get_by_email(email)
                if user is None:
                    user = UserRepository.create_without_password(
                        email,
                        first_name=_claim_text(claims, "given_name"),
                        last_name=_claim_text(claims, "family_name"),
                    )
                elif not _may_link_by_email(user) or (
                    SsoIdentityRepository.exists_for_user(user)
                ):
                    raise AuthenticationError(
                        "An account with this email already exists. "
                        "Sign in with your password."
                    )
                SsoIdentityRepository.create(user=user, issuer=issuer, subject=subject)
        except IntegrityError:
            # A concurrent first login bound the identity or created the account.
            user = SsoIdentityRepository.get_user(issuer, subject)
            if user is None:
                raise AuthenticationError("SSO login failed. Try again.") from None
        return user


def _may_link_by_email(user: User) -> bool:
    """Return whether a verified email may bind an identity to *user*.

    Only accounts without a usable password and without staff rights qualify,
    i.e. accounts that SSO provisioned itself. Password and staff accounts are
    never taken over through an email match; admins bind them explicitly.
    """
    has_password = bool(user.password) and user.has_usable_password()
    return not (has_password or user.is_staff or user.is_superuser)
