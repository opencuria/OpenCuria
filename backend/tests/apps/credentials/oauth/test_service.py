"""Tests for connecting, completing and disconnecting MCP OAuth credentials."""

from __future__ import annotations

import json
import uuid
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from apps.credentials.enums import CredentialType
from apps.credentials.exceptions import OAuthError
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthAuthorizationState,
)
from apps.credentials.oauth.service import (
    MAX_CODE_LENGTH,
    ConnectionRequest,
    CredentialOAuthSvc,
)
from apps.organizations.models import Membership, MembershipRole, Organization
from common.exceptions import AuthenticationError, ConflictError, NotFoundError
from common.utils import decrypt_value, encrypt_value
from tests.apps.accounts.factories import create_user
from tests.apps.credentials.oauth_fixtures import (
    create_registration,
    fake_provider,
    use_local_callback,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def oauth(context, settings, monkeypatch) -> CredentialOAuthSvc:
    """The service with a faked provider and a recorded token endpoint."""
    use_local_callback(settings)
    server = context[4]
    fake_provider(monkeypatch, create_registration(server), resource=server.url)
    return CredentialOAuthSvc()


@pytest.fixture
def token_requests(monkeypatch) -> list[dict[str, Any]]:
    """Record token endpoint calls and answer with a bearer token."""
    calls: list[dict[str, Any]] = []

    def post_token(url: str, form: dict[str, str], **kwargs: object) -> dict[str, Any]:
        calls.append({"url": url, "form": form, **kwargs})
        return {"access_token": "access-1", "refresh_token": "refresh-1"}

    monkeypatch.setattr("apps.credentials.oauth.tokens.post_token", post_token)
    return calls


def _request(context, **fields: Any) -> ConnectionRequest:
    user, org, service, _, _, _ = context
    values: dict[str, Any] = {
        "user": user,
        "organization_id": org.id,
        "request_scheme": "http",
        "request_host": "127.0.0.1:8000",
        "service_id": service.id,
        **fields,
    }
    return ConnectionRequest(**values)


def _member(org: Organization, email: str) -> Any:
    user = create_user(email, password="x")
    Membership.objects.create(user=user, organization=org, role=MembershipRole.MEMBER)
    return user


def _start(oauth: CredentialOAuthSvc, request: ConnectionRequest) -> tuple[str, str]:
    url, binding, cookie = oauth.start_connection(request)
    assert cookie.startswith("mcp_oauth_")
    return parse_qs(urlparse(url).query)["state"][0], binding


def _oauth_credential(context, **owner: Any) -> Credential:
    _, _, service, _, server, _ = context
    return Credential.objects.create(
        service=service,
        name="Grant",
        encrypted_value=encrypt_value(json.dumps({"access_token": "old"})),
        oauth_server_url=server.url,
        oauth_resource=server.url,
        oauth_registration=create_registration(server),
        oauth_status="connected",
        **owner,
    )


def test_a_member_connects_a_personal_credential(
    context, oauth: CredentialOAuthSvc, token_requests: list[dict[str, Any]]
) -> None:
    """The code is redeemed with the PKCE verifier; the grant is stored encrypted."""
    user, org, service, _, server, _ = context
    member = _member(org, "member-connect@test.local")

    state, binding = _start(oauth, _request(context, user=member, name=" Mine "))
    row = McpOAuthAuthorizationState.objects.get()
    credential_id = oauth.complete_authorization(
        raw_state=state, binding=binding, code="provider-code"
    )

    credential = Credential.objects.get(id=credential_id)
    assert (credential.user_id, credential.organization_id) == (member.id, None)
    assert credential.name == "Mine"
    assert credential.service_id == service.id
    assert "access-1" not in credential.encrypted_value
    assert json.loads(decrypt_value(credential.encrypted_value))["access_token"] == (
        "access-1"
    )
    [call] = token_requests
    assert call["form"]["grant_type"] == "authorization_code"
    assert call["form"]["code"] == "provider-code"
    assert call["form"]["code_verifier"] == decrypt_value(row.encrypted_code_verifier)
    assert call["form"]["resource"] == server.url
    assert user.id != member.id


def test_only_admins_connect_organization_credentials(
    context, oauth: CredentialOAuthSvc
) -> None:
    """A member asking for an organization credential is refused before the flow."""
    member = _member(context[1], "member-org@test.local")

    with pytest.raises(AuthenticationError, match="Admin role required"):
        oauth.start_connection(
            _request(context, user=member, organization_credential=True)
        )

    assert not McpOAuthAuthorizationState.objects.exists()


def test_admins_connect_organization_credentials(
    context, oauth: CredentialOAuthSvc, token_requests: list[dict[str, Any]]
) -> None:
    """An admin's organization credential belongs to the organization."""
    state, binding = _start(oauth, _request(context, organization_credential=True))

    credential = Credential.objects.get(
        id=oauth.complete_authorization(raw_state=state, binding=binding, code="c")
    )

    assert (credential.user_id, credential.organization_id) == (None, context[1].id)
    assert len(token_requests) == 1


def test_non_oauth_or_foreign_services_are_not_found(
    context, oauth: CredentialOAuthSvc
) -> None:
    """Env services and another organization's services cannot be connected."""
    env = CredentialService.objects.create(
        name="Env", slug="env-oauth-svc", credential_type=CredentialType.ENV
    )
    other = Organization.objects.create(name="Other", slug="other-oauth-svc")
    foreign = CredentialService.objects.create(
        name="Foreign",
        slug="foreign-oauth",
        organization=other,
        credential_type=CredentialType.MCP_OAUTH,
        oauth_server_url="https://mcp.example/mcp",
    )

    for service_id in (env.id, foreign.id, uuid.uuid4(), None):
        with pytest.raises(NotFoundError):
            oauth.start_connection(_request(context, service_id=service_id))


def test_inactive_services_cannot_be_connected(
    context, oauth: CredentialOAuthSvc
) -> None:
    """A service the organization deactivated is a conflict."""
    from apps.credentials.models import OrgCredentialServiceActivation

    OrgCredentialServiceActivation.objects.filter(
        credential_service=context[2]
    ).delete()

    with pytest.raises(ConflictError) as raised:
        oauth.start_connection(_request(context))

    assert raised.value.code == "service_inactive"


def test_the_browser_origin_must_match_the_callback(
    context, oauth: CredentialOAuthSvc
) -> None:
    """A connect request from another host never starts a flow."""
    with pytest.raises(OAuthError):
        oauth.start_connection(_request(context, request_host="evil.example"))

    assert not McpOAuthAuthorizationState.objects.exists()


def test_reconnect_keeps_the_credential_and_its_name(
    context, oauth: CredentialOAuthSvc, token_requests: list[dict[str, Any]]
) -> None:
    """Reconnecting replaces the grant of the selected row in place."""
    credential = _oauth_credential(context, user=context[0])

    state, binding = _start(
        oauth, _request(context, service_id=None, credential_id=credential.id)
    )
    assert oauth.complete_authorization(raw_state=state, binding=binding, code="c") == (
        credential.id
    )

    credential.refresh_from_db()
    assert credential.name == "Grant"
    assert json.loads(decrypt_value(credential.encrypted_value))["access_token"] == (
        "access-1"
    )
    assert Credential.objects.filter(service=context[2]).count() == 1
    assert len(token_requests) == 1


def test_reconnect_targets_must_be_own_or_this_organizations(
    context, oauth: CredentialOAuthSvc
) -> None:
    """Another user's or organization's credential reads as not found."""
    other_org = Organization.objects.create(name="Other", slug="other-reconnect")
    foreign_personal = _oauth_credential(
        context, user=create_user("stranger@test.local")
    )
    foreign_org = _oauth_credential(context, organization=other_org)
    env_service = CredentialService.objects.create(
        name="Env", slug="env-reconnect", credential_type=CredentialType.ENV
    )
    env = Credential.objects.create(
        user=context[0], service=env_service, name="Env", encrypted_value="x"
    )

    for credential in (foreign_personal, foreign_org, env):
        with pytest.raises(NotFoundError):
            oauth.start_connection(
                _request(context, service_id=None, credential_id=credential.id)
            )


def test_members_cannot_reconnect_organization_credentials(
    context, oauth: CredentialOAuthSvc
) -> None:
    """Reconnecting an organization credential needs the admin role."""
    credential = _oauth_credential(context, organization=context[1])
    member = _member(context[1], "member-reconnect@test.local")

    with pytest.raises(AuthenticationError):
        oauth.start_connection(
            _request(context, user=member, service_id=None, credential_id=credential.id)
        )


def test_a_denied_authorization_burns_the_state(
    context, oauth: CredentialOAuthSvc, token_requests: list[dict[str, Any]]
) -> None:
    """The provider's error is final; the state cannot be replayed with a code."""
    state, binding = _start(oauth, _request(context))

    with pytest.raises(OAuthError, match="denied"):
        oauth.complete_authorization(
            raw_state=state, binding=binding, error="access_denied"
        )
    with pytest.raises(OAuthError):
        oauth.complete_authorization(raw_state=state, binding=binding, code="c")

    assert token_requests == []
    assert not Credential.objects.filter(service=context[2]).exists()


@pytest.mark.parametrize("code", ["", "x" * (MAX_CODE_LENGTH + 1)])
def test_missing_or_oversized_codes_are_refused(
    context,
    oauth: CredentialOAuthSvc,
    token_requests: list[dict[str, Any]],
    code: str,
) -> None:
    """Invalid callbacks never reach the token endpoint."""
    state, binding = _start(oauth, _request(context))

    with pytest.raises(OAuthError, match="callback is invalid"):
        oauth.complete_authorization(raw_state=state, binding=binding, code=code)

    assert token_requests == []


def test_a_code_of_the_maximum_length_is_redeemed(
    context, oauth: CredentialOAuthSvc, token_requests: list[dict[str, Any]]
) -> None:
    """The limit is inclusive."""
    state, binding = _start(oauth, _request(context))

    oauth.complete_authorization(
        raw_state=state, binding=binding, code="x" * MAX_CODE_LENGTH
    )

    assert len(token_requests) == 1


def test_disconnect_clears_an_own_grant(context, oauth: CredentialOAuthSvc) -> None:
    """The grant is dropped; the row and its links stay."""
    user, org, _, _, _, workspace = context
    credential = _oauth_credential(context, user=user)
    workspace.credentials.add(credential)

    oauth.disconnect(credential_id=credential.id, user=user, organization_id=org.id)

    credential.refresh_from_db()
    assert (credential.oauth_status, credential.encrypted_value) == ("disconnected", "")
    assert workspace.credentials.filter(id=credential.id).exists()


def test_disconnecting_organization_grants_needs_an_admin(
    context, oauth: CredentialOAuthSvc
) -> None:
    """Members get an authentication error; admins clear the grant."""
    user, org, _, _, _, _ = context
    credential = _oauth_credential(context, organization=org)
    member = _member(org, "member-disconnect@test.local")

    with pytest.raises(AuthenticationError, match="Admin role required"):
        oauth.disconnect(
            credential_id=credential.id, user=member, organization_id=org.id
        )
    credential.refresh_from_db()
    assert credential.oauth_status == "connected"

    oauth.disconnect(credential_id=credential.id, user=user, organization_id=org.id)
    credential.refresh_from_db()
    assert credential.oauth_status == "disconnected"


def test_disconnect_refuses_credentials_the_caller_does_not_own(
    context, oauth: CredentialOAuthSvc
) -> None:
    """Foreign, other-organization, non-OAuth and unknown ids are not found."""
    user, org, _, _, _, _ = context
    other_org = Organization.objects.create(name="Other", slug="other-disconnect")
    env_service = CredentialService.objects.create(
        name="Env", slug="env-disconnect", credential_type=CredentialType.ENV
    )
    candidates = [
        _oauth_credential(context, user=create_user("owner2@test.local")).id,
        _oauth_credential(context, organization=other_org).id,
        Credential.objects.create(
            user=user, service=env_service, name="Env", encrypted_value="x"
        ).id,
        uuid.uuid4(),
    ]

    for credential_id in candidates:
        with pytest.raises(NotFoundError):
            oauth.disconnect(
                credential_id=credential_id, user=user, organization_id=org.id
            )
