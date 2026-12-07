"""Plugin API rules for MCP OAuth servers and their credential services."""

from __future__ import annotations

from typing import Any

import pytest
from django.test import Client

from apps.credentials.domain import ServiceDefinition
from apps.credentials.enums import CredentialType
from apps.credentials.models import OrgCredentialServiceActivation
from apps.plugins import api as plugins_api
from tests.apps.plugins.api_fixtures import api_context, patch_json, post_json
from tests.support.routes import served_by

served = served_by(plugins_api)


@pytest.mark.django_db
def test_oauth_plugin_references_existing_service_endpoint(client: Client):
    ctx = api_context()
    from apps.credentials.services.service_definitions import CredentialServiceSvc

    service = CredentialServiceSvc().create_service(
        ServiceDefinition(
            name="Reusable MCP",
            slug="reusable-mcp",
            credential_type=CredentialType.MCP_OAUTH,
            label="Connect",
            oauth_server_url="https://mcp.example/mcp",
        ),
        organization_id=ctx["org"].id,
    )
    OrgCredentialServiceActivation.objects.create(
        organization=ctx["org"], credential_service=service
    )
    body: dict[str, Any] = {
        "name": "OAuth plugin",
        "slug": "oauth-plugin",
        "scope": "organization",
        "mcp_servers": [
            {
                "name": "MCP",
                "transport": "streamable_http",
                "url": service.oauth_server_url,
                "auth_type": "oauth",
                "oauth_requirement_key": "connect",
            }
        ],
        "credential_requirements": [{"key": "connect", "service_id": str(service.id)}],
    }
    response = post_json(client, "/api/v1/plugins/", ctx["headers"], body)
    assert response.status_code == 201, response.content
    assert response.json()["credential_requirements"][0]["service_id"] == str(
        service.id
    )
    assert not hasattr(service, "plugin_owned")

    mismatched = {
        **body,
        "slug": "bad-endpoint",
        "mcp_servers": [{**body["mcp_servers"][0], "url": "https://other.example/mcp"}],
    }
    invalid = post_json(client, "/api/v1/plugins/", ctx["headers"], mismatched)
    assert invalid.status_code == 400


@pytest.mark.django_db
def test_plugin_rejects_oauth_endpoint_change(client: Client):
    """OAuth plugin endpoints cannot diverge from their service endpoint."""
    ctx = api_context()
    from apps.credentials.services.service_definitions import CredentialServiceSvc

    service = CredentialServiceSvc().create_service(
        ServiceDefinition(
            name="Connect One",
            slug="connect-one",
            credential_type=CredentialType.MCP_OAUTH,
            label="Connect",
            oauth_server_url="https://one.example/mcp",
        ),
        organization_id=ctx["org"].id,
    )
    OrgCredentialServiceActivation.objects.create(
        organization=ctx["org"], credential_service=service
    )
    body = {
        "name": "OAuth Rename",
        "slug": "oauth-rename",
        "scope": "organization",
        "skills": [{"name": "Guide", "slug": "guide", "body": "# Guide"}],
        "mcp_servers": [
            {
                "name": "One",
                "slug": "one",
                "transport": "streamable_http",
                "url": service.oauth_server_url,
                "auth_type": "oauth",
                "oauth_requirement_key": "one_auth",
            }
        ],
        "credential_requirements": [{"key": "one_auth", "service_id": str(service.id)}],
    }
    created = post_json(client, "/api/v1/plugins/", ctx["headers"], body)
    assert created.status_code == 201, created.content
    plugin_id = created.json()["id"]
    server = created.json()["mcp_servers"][0]
    changed_server = {**server, "url": "https://one-new.example/mcp"}
    response = patch_json(
        client,
        f"/api/v1/plugins/{plugin_id}/",
        ctx["headers"],
        {
            "mcp_servers": [changed_server],
            "credential_requirements": [
                {"key": "one_auth", "service_id": str(service.id)}
            ],
        },
    )
    assert response.status_code == 400
    refreshed = next(
        plugin
        for plugin in client.get("/api/v1/plugins/", headers=ctx["headers"]).json()
        if plugin["id"] == plugin_id
    )
    assert refreshed["mcp_servers"][0]["url"] == service.oauth_server_url


@pytest.mark.django_db
def test_oauth_server_urls_require_clean_https_urls(client: Client):
    from apps.plugins.services.validation import normalize_mcp_payload

    base = {
        "name": "OAuth MCP",
        "transport": "streamable_http",
        "auth_type": "oauth",
        "oauth_requirement_key": "connect",
        "url": "https://mcp.example/mcp",
    }
    assert normalize_mcp_payload(base)["url"] == base["url"]
    for url in (
        "http://mcp.example/mcp",
        "https://user:pass@mcp.example/mcp",
        "https://mcp.example/mcp?token=secret",
        "https://mcp.example/mcp#fragment",
        "https://mcp.example/mcp?",
        "https://mcp.example/mcp#",
    ):
        with pytest.raises(ValueError, match="HTTPS URL"):
            normalize_mcp_payload({**base, "url": url})
