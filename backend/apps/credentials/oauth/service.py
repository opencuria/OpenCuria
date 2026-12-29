"""Connect, complete and disconnect service-owned MCP OAuth credentials."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from apps.accounts.models import User
from apps.credentials.enums import CredentialType
from apps.credentials.exceptions import OAuthError
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
    McpOAuthClientRegistration,
)
from apps.credentials.repositories.credentials import (
    CredentialRepository,
    CredentialServiceRepository,
    OrgCredentialServiceActivationRepository,
)
from apps.organizations.models import Membership, Organization
from apps.organizations.services.organizations import OrganizationService
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.utils import decrypt_value, encrypt_value

from . import flow, tokens, transport
from .grants import OAuthGrantService, membership_permits, registration_unchanged
from .repositories import McpOAuthRepository

#: The longest authorization code a callback may carry.
MAX_CODE_LENGTH = 8192


@dataclass(frozen=True)
class ConnectionRequest:
    """A browser asks to authorize an OAuth service or reconnect a credential.

    Exactly one of ``service_id`` (fresh connection) and ``credential_id``
    (reconnect) is set. ``request_scheme``/``request_host`` are the browser
    API request's origin, which must match the configured callback.
    """

    user: User
    organization_id: uuid.UUID
    request_scheme: str
    request_host: str
    organization_credential: bool = False
    service_id: uuid.UUID | None = None
    credential_id: uuid.UUID | None = None
    name: str = ""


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

    def _fresh_target(
        self, service_id: uuid.UUID | None, organization_id: uuid.UUID
    ) -> CredentialService:
        """Return a visible OAuth service activated for the organization.

        Raises:
            NotFoundError: The service is not a visible OAuth service.
            ConflictError: The service is inactive for the organization.
        """
        if service_id is None:
            raise NotFoundError("CredentialService", "")
        service = self.services.get_visible_by_id(service_id, organization_id)
        if service is None or service.credential_type != CredentialType.MCP_OAUTH.value:
            raise NotFoundError("CredentialService", str(service_id))
        if service.id not in self.activations.activated_service_ids(organization_id):
            raise ConflictError(
                "Credential service is inactive for this organization",
                code="service_inactive",
            )
        return service

    def _reconnect_target(
        self, user: User, organization_id: uuid.UUID, credential_id: uuid.UUID
    ) -> tuple[CredentialService, Credential]:
        """Return the user's own or this organization's OAuth credential.

        Its service must be visible. Membership and admin checks remain with
        the caller.

        Raises:
            NotFoundError: The credential is not a visible OAuth target.
        """
        credential = self.oauth.get_reconnect_target(credential_id)
        if (
            credential is None
            or credential.service.credential_type != CredentialType.MCP_OAUTH.value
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

    def start_connection(self, request: ConnectionRequest) -> tuple[str, str, str]:
        """Start fresh authorization or reconnect one explicitly selected row.

        Returns the authorization URL, the browser binding and its cookie name.
        """
        organization = self.organizations.require_organization(request.organization_id)
        target = (
            self._start_fresh(request, organization)
            if request.credential_id is None
            else self._start_reconnect(request, organization, request.credential_id)
        )
        flow.validate_browser_request_origin(
            request_scheme=request.request_scheme, request_host=request.request_host
        )
        return flow.start_flow(target)

    def _start_fresh(
        self, request: ConnectionRequest, organization: Organization
    ) -> flow.FlowTarget:
        membership = self.organizations.require_active_membership(
            request.user.id, organization.id
        )
        service = self._fresh_target(request.service_id, organization.id)
        _require_admin_for_organization(
            membership, organization_credential=request.organization_credential
        )
        return flow.FlowTarget(
            user=request.user,
            organization=organization,
            service=service,
            organization_credential=request.organization_credential,
            credential_name=request.name.strip(),
        )

    def _start_reconnect(
        self,
        request: ConnectionRequest,
        organization: Organization,
        credential_id: uuid.UUID,
    ) -> flow.FlowTarget:
        service, credential = self._reconnect_target(
            request.user, organization.id, credential_id
        )
        organization_credential = credential.user_id is None
        membership = self.organizations.require_active_membership(
            request.user.id, organization.id
        )
        _require_admin_for_organization(
            membership, organization_credential=organization_credential
        )
        return flow.FlowTarget(
            user=request.user,
            organization=organization,
            service=service,
            organization_credential=organization_credential,
            credential=credential,
            credential_name=(request.name or credential.name).strip(),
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
        if not code or len(code) > MAX_CODE_LENGTH:
            raise OAuthError("OAuth callback is invalid")
        registration = self._precheck(state)
        token = self._exchange_code(state, registration, code)
        payload = tokens.authorization_grant_payload(state, token)
        try:
            return self.grants.persist(
                state=state, encrypted_value=encrypt_value(json.dumps(payload))
            )
        except ValueError as exc:
            raise AuthenticationError(str(exc)) from None

    def _precheck(
        self, state: McpOAuthAuthorizationState
    ) -> McpOAuthClientRegistration:
        """Require the member, service, registration and target to be unchanged."""
        service = self.oauth.get_service(state.service_id)
        registration = self.oauth.get_registration(state.registration_id)
        membership = self.organizations.get_active_membership(
            state.user_id, state.organization_id
        )
        if not membership_permits(state, membership):
            raise AuthenticationError("OAuth authorization is no longer permitted")
        if (
            registration is None
            or not registration_unchanged(state, service, registration)
            or not self.oauth.service_visible_to_org(
                state.service_id, state.organization_id
            )
        ):
            raise AuthenticationError("OAuth endpoint or registration changed")
        if state.reconnect_existing:
            target = (
                self.oauth.get_reconnect_target(state.credential_id)
                if state.credential_id
                else None
            )
            if not self.grants.reconnect_target_valid(state, target):
                raise NotFoundError("Credential", str(state.credential_id))
        elif not self.oauth.service_active_for_org(
            state.service_id, state.organization_id
        ):
            raise ConflictError(
                "OAuth service is inactive for this organization",
                code="service_inactive",
            )
        return registration

    @staticmethod
    def _exchange_code(
        state: McpOAuthAuthorizationState,
        registration: McpOAuthClientRegistration,
        code: str,
    ) -> tokens.TokenResponse:
        """Redeem the authorization code at the registration's token endpoint."""
        auth, post_secret = tokens.client_auth(registration)
        with transport.flow_deadline():
            return tokens.post_token(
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

    def disconnect(
        self, *, credential_id: uuid.UUID, user: User, organization_id: uuid.UUID
    ) -> None:
        """Clear an owned OAuth grant without detaching existing workspace links."""
        credential = self.credentials.get_by_id(credential_id)
        if (
            credential is None
            or credential.service.credential_type != CredentialType.MCP_OAUTH.value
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


def _require_admin_for_organization(
    membership: Membership, *, organization_credential: bool
) -> None:
    """Only organization admins connect organization credentials."""
    if organization_credential and membership.role != "admin":
        raise AuthenticationError("Admin role required for organization credentials")
