"""Service-scoped OAuth API contract tests."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.credentials.enums import CredentialType
from apps.credentials.models import (
    Credential,
    CredentialService,
    McpOAuthClientRegistration,
    OrgCredentialServiceActivation,
)
from apps.credentials.oauth.service import CredentialOAuthSvc
from apps.organizations.models import Membership, MembershipRole, Organization
from common.exceptions import AuthenticationError, ConflictError


@pytest.mark.django_db
def test_callback_commit_rechecks_registration_membership_service_and_activation(
    settings, monkeypatch
):
    settings.DEBUG = True
    settings.MCP_OAUTH_CALLBACK_URL = "http://127.0.0.1:8000/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = (
        "http://127.0.0.1:8080/?settings=credentials"
    )
    user = get_user_model().objects.create_user(
        email="oauth-revalidation@test.local", password="x"
    )
    org = Organization.objects.create(name="Recheck org", slug="oauth-recheck-org")
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)
    endpoint = "https://mcp.recheck.test/mcp"
    service = CredentialService.objects.create(
        name="Recheck MCP",
        slug="recheck-mcp",
        organization=org,
        credential_type=CredentialType.MCP_OAUTH,
        oauth_server_url=endpoint,
    )
    activation = OrgCredentialServiceActivation.objects.create(
        organization=org, credential_service=service
    )
    registration = McpOAuthClientRegistration.objects.create(
        server_url=endpoint,
        callback_url=settings.MCP_OAUTH_CALLBACK_URL,
        issuer="https://auth.recheck.test",
        client_id="recheck-client",
        authorization_endpoint="https://auth.recheck.test/authorize",
        token_endpoint="https://auth.recheck.test/token",
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.discover",
        lambda _url: (
            {"_challenge_scope": ""},
            {"issuer": registration.issuer},
            endpoint,
        ),
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.flow.register_client", lambda *_args: registration
    )
    monkeypatch.setattr(
        "apps.credentials.oauth.transport.validate_endpoint",
        lambda url, **_kwargs: (url, ("93.184.216.34",)),
    )
    token_calls = []
    monkeypatch.setattr(
        "apps.credentials.oauth.tokens.post_token",
        lambda *_args, **_kwargs: (
            token_calls.append(True)
            or {
                "access_token": "rechecked-access",
                "refresh_token": "rechecked-refresh",
            }
        ),
    )
    client = Client()
    access_token = DjangoJWTBackend().generate_tokens(user).access_token
    headers = {
        "HTTP_AUTHORIZATION": f"Bearer {access_token}",
        "HTTP_X_ORGANIZATION_ID": str(org.id),
        "HTTP_HOST": "127.0.0.1:8000",
    }

    def begin():
        response = client.post(
            f"/api/v1/credential-services/{service.id}/oauth/connect/",
            data=json.dumps({"name": "Recheck"}),
            content_type="application/json",
            **headers,
        )
        assert response.status_code == 200
        state = parse_qs(urlparse(response.json()["authorization_url"]).query)["state"][
            0
        ]
        cookie = next(key for key in response.cookies if key.startswith("mcp_oauth_"))
        return state, cookie, response.cookies[cookie].value

    state, cookie, binding = begin()
    registration.client_id = "changed-client"
    registration.save(update_fields=["client_id"])
    response = Client().get(
        f"/api/v1/mcp-oauth/callback/?state={state}&code=provider-code",
        HTTP_COOKIE=f"{cookie}={binding}",
        HTTP_HOST="127.0.0.1:8000",
    )
    assert "oauth_result=error" in response["Location"]
    assert token_calls == []
    registration.client_id = "recheck-client"
    registration.save(update_fields=["client_id"])

    state, cookie, binding = begin()
    Membership.objects.filter(user=user, organization=org).delete()
    with pytest.raises(Exception, match="no longer permitted"):
        CredentialOAuthSvc().complete_authorization(
            raw_state=state, binding=binding, code="provider-code"
        )
    assert token_calls == []
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)

    state, cookie, binding = begin()
    service.oauth_server_url = "https://changed.recheck.test/mcp"
    service.save(update_fields=["oauth_server_url"])
    with pytest.raises(AuthenticationError):
        CredentialOAuthSvc().complete_authorization(
            raw_state=state, binding=binding, code="provider-code"
        )
    assert token_calls == []
    service.oauth_server_url = endpoint
    service.save(update_fields=["oauth_server_url"])

    state, cookie, binding = begin()
    activation.delete()
    with pytest.raises(ConflictError):
        CredentialOAuthSvc().complete_authorization(
            raw_state=state, binding=binding, code="provider-code"
        )
    assert token_calls == []
    assert not Credential.objects.filter(service=service).exists()


@pytest.mark.django_db
def test_connect_resolves_the_header_organization_before_membership():
    """Unknown organizations are 404; existing ones without membership are 403."""
    import uuid

    user = get_user_model().objects.create_user(
        email="oauth-org-lookup@test.local", password="x"
    )
    org = Organization.objects.create(name="Lookup org", slug="oauth-lookup-org")
    service = CredentialService.objects.create(
        name="Lookup MCP",
        slug="lookup-mcp",
        credential_type=CredentialType.MCP_OAUTH,
        oauth_server_url="https://mcp.example.test/mcp",
    )
    token = DjangoJWTBackend().generate_tokens(user).access_token
    unknown_org_id = uuid.uuid4()

    def connect(org_id) -> tuple[int, dict]:
        response = Client().post(
            f"/api/v1/credential-services/{service.id}/oauth/connect/",
            data=json.dumps({"name": "Account"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_ORGANIZATION_ID=str(org_id),
            HTTP_HOST="127.0.0.1:8000",
        )
        return response.status_code, response.json()

    assert connect(unknown_org_id) == (
        404,
        {
            "detail": f"Organization '{unknown_org_id}' not found",
            "code": "not_found",
        },
    )
    assert connect(org.id) == (
        403,
        {
            "detail": "Active organization membership required",
            "code": "authentication_error",
        },
    )
