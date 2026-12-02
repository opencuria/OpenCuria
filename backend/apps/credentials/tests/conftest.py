"""Fixtures shared by the credential tests."""

from __future__ import annotations

import uuid

import pytest
from django.contrib.auth import get_user_model

from apps.credentials.enums import CredentialType
from apps.credentials.models import CredentialService
from apps.organizations.models import Membership, MembershipRole, Organization
from apps.plugins.models import Plugin, PluginCredentialRequirement, PluginMcpServer
from apps.runners.models.runners import Runner
from apps.runners.tests.factories import create_workspace
from common.utils import hash_token


@pytest.fixture
def context(db, settings):
    settings.MCP_OAUTH_CALLBACK_URL = "http://127.0.0.1:8000/api/v1/mcp-oauth/callback/"
    settings.MCP_OAUTH_FRONTEND_RETURN_URL = (
        "http://127.0.0.1:8080/?settings=credentials"
    )
    user = get_user_model().objects.create_user(
        email=f"oauth-{uuid.uuid4().hex[:8]}@test.local", password="secret"
    )
    org = Organization.objects.create(
        name="OAuth Org", slug=f"oauth-{uuid.uuid4().hex[:8]}"
    )
    Membership.objects.create(user=user, organization=org, role=MembershipRole.ADMIN)
    plugin_slug = f"oauth-{uuid.uuid4().hex[:8]}"
    plugin = Plugin.objects.create(
        name="OAuth plugin", slug=plugin_slug, organization=org
    )
    service = CredentialService.objects.create(
        name="OAuth",
        slug=f"{plugin_slug}-oauth",
        organization=org,
        credential_type=CredentialType.MCP_OAUTH,
        oauth_server_url="https://mcp.example/mcp",
    )
    server = PluginMcpServer.objects.create(
        plugin=plugin,
        name="MCP",
        slug="mcp",
        transport="streamable_http",
        url="https://mcp.example/mcp",
        auth_type="oauth",
        oauth_requirement_key="mcp",
    )
    PluginCredentialRequirement.objects.create(
        plugin=plugin, key="mcp", credential_service=service, required=True
    )
    from apps.credentials.models import OrgCredentialServiceActivation

    OrgCredentialServiceActivation.objects.create(
        organization=org, credential_service=service
    )
    runner = Runner.objects.create(
        name="runner",
        api_token_hash=hash_token(uuid.uuid4().hex),
        organization=org,
    )
    workspace = create_workspace(runner=runner, name="ws", created_by=user)
    return user, org, service, plugin, server, workspace
