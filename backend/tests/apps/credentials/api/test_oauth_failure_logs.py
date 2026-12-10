"""Unexpected OAuth start and callback failures are logged without their text."""

from __future__ import annotations

import json
import uuid

import pytest
from django.test import Client

from apps.accounts.auth_backends import DjangoJWTBackend
from apps.credentials.api import oauth as oauth_api
from apps.organizations.models import Membership, MembershipRole, Organization
from tests.apps.accounts.factories import create_user
from tests.apps.credentials.oauth_fixtures import use_local_callback
from tests.support.rendered_logs import SECRET, rendered_logs

pytestmark = pytest.mark.django_db


class FailingOAuth:
    """Every flow step fails with a text that quotes a token."""

    def start_connection(self, request: object) -> tuple[str, str, str]:
        raise RuntimeError(f"registration answered {SECRET}")

    def complete_authorization(self, **values: object) -> uuid.UUID:
        raise RuntimeError(f"token endpoint answered {SECRET}")


def test_a_failed_start_and_callback_answer_generically_and_log_no_text(
    settings, monkeypatch
) -> None:
    use_local_callback(settings)
    user = create_user(email="oauth-logs@test.local", password="secret")
    organization = Organization.objects.create(name="OAuth logs", slug="oauth-logs")
    Membership.objects.create(
        user=user, organization=organization, role=MembershipRole.ADMIN
    )
    monkeypatch.setattr(oauth_api, "CredentialOAuthSvc", FailingOAuth)
    token = DjangoJWTBackend().generate_tokens(user).access_token
    client = Client()

    with rendered_logs() as logs:
        started = client.post(
            f"/api/v1/credential-services/{uuid.uuid4()}/oauth/connect/",
            data=json.dumps({"name": "OAuth"}),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token}",
            HTTP_X_ORGANIZATION_ID=str(organization.id),
            HTTP_HOST="127.0.0.1:8000",
        )
        called_back = client.get(
            "/api/v1/mcp-oauth/callback/?code=c&state=s", HTTP_HOST="127.0.0.1:8000"
        )

    assert started.status_code == 400
    assert started.json()["detail"] == "OAuth connection could not be started"
    assert called_back.status_code == 302
    assert "oauth_result=error" in called_back["Location"]
    logs.assert_secret_safe("mcp_oauth_start_failed")
    logs.assert_secret_safe("mcp_oauth_callback_failed")
