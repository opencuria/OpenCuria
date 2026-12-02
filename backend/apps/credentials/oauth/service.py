"""Connect, complete and disconnect service-owned MCP OAuth credentials."""

from __future__ import annotations

import json
import uuid

from apps.credentials.enums import CredentialType
from apps.credentials.exceptions import OAuthError
from apps.credentials.models import Credential, CredentialService
from apps.credentials.repositories.credentials import (
    CredentialRepository,
    CredentialServiceRepository,
    OrgCredentialServiceActivationRepository,
)
from apps.organizations.services import OrganizationService
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.utils import decrypt_value, encrypt_value

from . import flow, tokens, transport
from .grants import OAuthGrantService
from .metadata import registration_fingerprint, registration_metadata_safe
from .repositories import McpOAuthRepository


class CredentialOAuthSvc:
    """Orchestrate service-owned OAuth authorization and credential mutations."""

    def __init__(self) -> None:
        self.credentials = CredentialRepository
        self.services = CredentialServiceRepository
        self.oauth = McpOAuthRepository
        self.activations = OrgCredentialServiceActivationRepository
        self.organizations = OrganizationService()
        self.grants = OAuthGrantService(
            repository=self.oauth, organizations=self.organizations
        )

    def resolve_connection_target(
        self,
        *,
        user,
        organization_id: uuid.UUID,
        service_id: uuid.UUID | None = None,
        credential_id: uuid.UUID | None = None,
    ) -> tuple[CredentialService, Credential | None]:
        """Return the OAuth service and, for a reconnect, the owned credential.

        A fresh connection needs a visible OAuth service activated for the
        organization; a reconnect needs the user's own or this organization's
        OAuth credential of a visible service. Membership and admin checks
        remain with the caller.

        Raises:
            NotFoundError: The service or credential is not a visible OAuth target.
            ConflictError: The service is inactive for the organization.
        """
        if credential_id is None:
            if service_id is None:
                raise NotFoundError("CredentialService", "")
            service = self.services.get_visible_by_id(service_id, organization_id)
            if service is None or service.credential_type != CredentialType.MCP_OAUTH:
                raise NotFoundError("CredentialService", str(service_id))
            if service.id not in self.activations.activated_service_ids(
                organization_id
            ):
                raise ConflictError(
                    "Credential service is inactive for this organization",
                    code="service_inactive",
                )
            return service, None
        credential = self.oauth.get_reconnect_target(credential_id)
        if (
            credential is None
            or credential.service.credential_type != CredentialType.MCP_OAUTH
        ):
            raise NotFoundError("Credential", str(credential_id))
        service = self.services.get_visible_by_id(
            credential.service_id, organization_id
        )
        if service is None:
            raise NotFoundError("Credential", str(credential_id))
        if credential.user_id is not None:
            if credential.user_id != user.id:
                raise NotFoundError("Credential", str(credential_id))
        elif credential.organization_id != organization_id:
            raise NotFoundError("Credential", str(credential_id))
        return service, credential

    def start_connection(
        self,
        *,
        user,
        organization_id: uuid.UUID,
        organization_credential: bool,
        request_scheme: str,
        request_host: str,
        service_id: uuid.UUID | None = None,
        credential_id: uuid.UUID | None = None,
        name: str = "",
    ) -> tuple[str, str, str]:
        """Start fresh authorization or reconnect one explicitly selected row."""
        organization = self.organizations.require_organization(organization_id)
        if credential_id is None:
            membership = self.organizations.require_active_membership(
                user.id, organization.id
            )
        service, credential = self.resolve_connection_target(
            user=user,
            organization_id=organization.id,
            service_id=service_id,
            credential_id=credential_id,
        )
        if credential is not None:
            organization_credential = credential.user_id is None
            membership = self.organizations.require_active_membership(
                user.id, organization.id
            )
        if organization_credential and membership.role != "admin":
            raise AuthenticationError(
                "Admin role required for organization credentials"
            )
        flow.validate_browser_request_origin(
            request_scheme=request_scheme, request_host=request_host
        )
        return flow.start_flow(
            user=user,
            organization=organization,
            service=service,
            organization_credential=organization_credential,
            credential=credential,
            credential_name=(name or (credential.name if credential else "")).strip(),
        )

    def complete_authorization(
        self, *, raw_state: str, binding: str, code: str = "", error: str = ""
    ) -> uuid.UUID:
        """Exchange a callback code, then commit it under locked revalidation.

        No transaction or row lock is held while the token endpoint answers:
        the pre-checks below only avoid sending the code to a changed
        registration, and :meth:`OAuthGrantService.persist` rechecks
        everything under lock before it writes.
        """
        # Commit one-use state consumption independently so failed callbacks
        # cannot replay an authorization code.
        state = flow.consume_callback_state(raw_state, binding)
        if error:
            raise OAuthError("Authorization was denied")
        if not isinstance(code, str) or not code or len(code) > 8192:
            raise OAuthError("OAuth callback is invalid")

        service = self.oauth.get_service(state.service_id)
        registration = self.oauth.get_registration(state.registration_id)
        membership = self.organizations.get_active_membership(
            state.user_id, state.organization_id
        )
        target = (
            self.oauth.get_reconnect_target(state.credential_id)
            if state.reconnect_existing and state.credential_id
            else None
        )
        if membership is None or (
            state.organization_credential and membership.role != "admin"
        ):
            raise AuthenticationError("OAuth authorization is no longer permitted")
        if (
            service is None
            or registration is None
            or service.credential_type != CredentialType.MCP_OAUTH
            or service.oauth_server_url != state.server_url
            or not self.oauth.service_visible_to_org(
                state.service_id, state.organization_id
            )
            or not registration_metadata_safe(
                registration,
                expected_url=state.server_url,
                expected_issuer=state.issuer,
                expected_callback=state.redirect_uri,
            )
            or registration_fingerprint(registration) != state.registration_fingerprint
        ):
            raise AuthenticationError("OAuth endpoint or registration changed")
        if state.reconnect_existing:
            if (
                target is None
                or target.service_id != state.service_id
                or target.oauth_server_url != state.credential_server_url_snapshot
                or not self.grants.owner_matches_state(state, target)
                or not self.oauth.service_visible_to_org(
                    target.service_id, state.organization_id
                )
            ):
                raise NotFoundError("Credential", str(state.credential_id))
        elif not self.oauth.service_active_for_org(
            state.service_id, state.organization_id
        ):
            raise ConflictError(
                "OAuth service is inactive for this organization",
                code="service_inactive",
            )

        secret = (
            decrypt_value(registration.encrypted_client_secret)
            if registration.encrypted_client_secret
            else ""
        )
        auth, post_secret = tokens.token_auth(registration, secret)
        with transport.flow_deadline():
            token = tokens.post_token(
                registration.token_endpoint,
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": state.redirect_uri,
                    "client_id": registration.client_id,
                    "code_verifier": decrypt_value(state.encrypted_code_verifier),
                    "resource": state.resource,
                },
                auth=auth,
                post_client_secret=post_secret,
            )
        payload = tokens.authorization_grant_payload(state, token)
        try:
            return self.grants.persist(
                state=state, encrypted_value=encrypt_value(json.dumps(payload))
            )
        except ValueError as exc:
            raise AuthenticationError(str(exc)) from None

    def disconnect(
        self, *, credential_id: uuid.UUID, user, organization_id: uuid.UUID
    ) -> None:
        """Clear an owned OAuth grant without detaching existing workspace links."""
        credential = self.credentials.get_by_id(credential_id)
        if (
            credential is None
            or credential.service.credential_type != CredentialType.MCP_OAUTH
            or credential.service.organization_id not in {None, organization_id}
        ):
            raise NotFoundError("Credential", str(credential_id))
        if credential.user_id is not None:
            if credential.user_id != user.id or credential.organization_id is not None:
                raise NotFoundError("Credential", str(credential_id))
        elif credential.organization_id != organization_id:
            raise NotFoundError("Credential", str(credential_id))
        elif not self._is_admin(user.id, organization_id):
            raise AuthenticationError("Admin role required")
        if not tokens.disconnect_credential(credential_id):
            raise NotFoundError("Credential", str(credential_id))

    def _is_admin(self, user_id: int, organization_id: uuid.UUID) -> bool:
        membership = self.organizations.get_active_membership(user_id, organization_id)
        return bool(membership and membership.role == "admin")
