"""MCP Registry search and import, public icons and plugins made from them."""

from __future__ import annotations

import json
from typing import Any

import pytest
from django.test import Client

from apps.accounts.models import APIKeyPermission
from apps.credentials.models import CredentialService
from apps.organizations.models import MembershipRole
from apps.plugins import api as plugins_api
from apps.plugins.models import Plugin
from apps.plugins.services.catalog import NOTION_PLUGIN_ID
from apps.plugins.services.icons import icon_from_bytes, store_icon
from apps.plugins.services.registry import ImportDraft, RegistryUnavailableError
from apps.plugins.services.registry_servers import (
    RegistryEntryError,
    choose_transport,
    parse_server,
)
from tests.apps.plugins.api_fixtures import api_context, patch_json, post_json

pytestmark = pytest.mark.django_db

SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1">'
    b'<path d="M0 0h1v1H0z"/></svg>'
)


def registry_entry(**fields: Any) -> dict[str, Any]:
    return {
        "name": "app.acme/acme",
        "version": "1.0.0",
        "title": "Acme",
        "description": "Deploys apps.",
        "websiteUrl": "https://acme.test",
        "remotes": [{"type": "streamable-http", "url": "https://mcp.acme.test/mcp"}],
        **fields,
    }


def test_icons_are_public_immutable_and_sandboxed(client: Client):
    icon = store_icon(icon_from_bytes(SVG, "image/svg+xml", source="test"))

    response = client.get(f"/api/v1/plugins/icons/{icon.sha256}/")

    assert response.status_code == 200
    assert response.content == bytes(icon.data)
    assert response["Content-Type"] == "image/svg+xml"
    assert "immutable" in response["Cache-Control"]
    assert "sandbox" in response["Content-Security-Policy"]
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["ETag"] == f'"{icon.sha256}"'
    assert client.get(f"/api/v1/plugins/icons/{'0' * 64}/").status_code == 404


def test_search_marks_catalog_integrations(client: Client, monkeypatch):
    ctx = api_context(role=MembershipRole.MEMBER)
    servers = [
        parse_server(registry_entry()),
        parse_server({"name": "com.notion/mcp", "version": "1.2.0"}),
    ]
    queries: list[str] = []
    monkeypatch.setattr(
        plugins_api.registry,
        "search",
        lambda query: queries.append(query) or servers,
    )

    response = client.get(
        "/api/v1/plugins/registry/?search=acme", headers=ctx["headers"]
    )

    assert response.status_code == 200
    assert response.json() == [
        {
            "name": "app.acme/acme",
            "version": "1.0.0",
            "title": "Acme",
            "description": "Deploys apps.",
            "website_url": "https://acme.test",
            "repository_url": "",
            "remote": True,
            "integration_id": None,
        },
        {
            "name": "com.notion/mcp",
            "version": "1.2.0",
            "title": "Notion",
            "description": "",
            "website_url": "",
            "repository_url": "",
            "remote": False,
            "integration_id": str(NOTION_PLUGIN_ID),
        },
    ]
    short = client.get("/api/v1/plugins/registry/?search=a", headers=ctx["headers"])
    assert short.json() == []
    assert queries == ["acme"]


def test_search_reports_an_unreachable_registry(client: Client, monkeypatch):
    ctx = api_context()

    def unreachable(query: str) -> list[Any]:
        raise RegistryUnavailableError("The MCP Registry is unreachable")

    monkeypatch.setattr(plugins_api.registry, "search", unreachable)
    response = client.get(
        "/api/v1/plugins/registry/?search=acme", headers=ctx["headers"]
    )

    assert response.status_code == 502
    assert response.json()["code"] == "registry_unavailable"


def test_import_fills_the_editor_with_config_icon_and_oauth(
    client: Client, monkeypatch
):
    ctx = api_context(role=MembershipRole.MEMBER)
    server = parse_server(registry_entry())
    icon = icon_from_bytes(SVG, "image/svg+xml", source="registry")
    store_icon(icon)
    service = CredentialService.objects.create(
        name="Acme OAuth",
        slug="acme-oauth",
        credential_type="mcp_oauth",
        oauth_server_url="https://mcp.acme.test/mcp",
    )
    draft = ImportDraft(server, choose_transport(server), "oauth", "acme", icon)
    monkeypatch.setattr(
        plugins_api.registry, "import_draft", lambda name, version: draft
    )

    response = post_json(
        client,
        "/api/v1/plugins/registry/import/",
        ctx["headers"],
        {"name": "app.acme/acme"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "name": "Acme",
        "description": "Deploys apps.",
        "registry_name": "app.acme/acme",
        "registry_version": "1.0.0",
        "website_url": "https://acme.test",
        "repository_url": "",
        "icon": icon.sha256,
        "icon_url": f"/plugins/icons/{icon.sha256}/",
        "mcp_config": {
            "mcpServers": {"acme": {"type": "http", "url": "https://mcp.acme.test/mcp"}}
        },
        "auth": "oauth",
        "oauth_service_id": str(service.id),
        # A remote without values to give brings no settings.
        "settings": [],
    }


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (RegistryEntryError("unrunnable"), 400),
        (RegistryUnavailableError("down"), 502),
    ],
)
def test_import_failures_map_to_statuses(client: Client, monkeypatch, failure, status):
    ctx = api_context()

    def fail(name: str, version: str) -> ImportDraft:
        raise failure

    monkeypatch.setattr(plugins_api.registry, "import_draft", fail)
    response = post_json(
        client, "/api/v1/plugins/registry/import/", ctx["headers"], {"name": "a/b"}
    )

    assert response.status_code == status


def test_registry_calls_need_their_api_key_scopes(client: Client):
    reader = api_context(permissions=[APIKeyPermission.PLUGINS_WRITE.value])
    assert (
        client.get("/api/v1/plugins/registry/?search=x", headers=reader["headers"])
    ).status_code == 403
    writer = api_context(permissions=[APIKeyPermission.PLUGINS_READ.value])
    response = post_json(
        client, "/api/v1/plugins/registry/import/", writer["headers"], {"name": "a/b"}
    )
    assert response.status_code == 403


def test_plugins_keep_their_registry_source_icon_and_links(client: Client):
    ctx = api_context(role=MembershipRole.MEMBER)
    icon = store_icon(icon_from_bytes(SVG, "image/svg+xml", source="registry"))
    body = {
        "name": "Acme",
        "icon": icon.sha256,
        "registry_name": "app.acme/acme",
        "registry_version": "1.0.0",
        "website_url": "https://acme.test",
        "repository_url": "https://github.com/acme/acme",
        "mcp_servers": [
            {
                "name": "Acme",
                "transport": "streamable_http",
                "url": "https://mcp.acme.test/mcp",
            }
        ],
    }

    created = post_json(client, "/api/v1/plugins/", ctx["headers"], body)

    assert created.status_code == 201, created.content
    plugin = created.json()
    assert plugin["origin"] == "personal"
    assert plugin["icon_url"] == f"/plugins/icons/{icon.sha256}/"
    assert (plugin["registry_name"], plugin["registry_version"]) == (
        "app.acme/acme",
        "1.0.0",
    )
    assert plugin["website_url"] == "https://acme.test"

    cleared = patch_json(
        client,
        f"/api/v1/plugins/{plugin['id']}/",
        ctx["headers"],
        {"icon": "", "website_url": ""},
    )
    assert cleared.status_code == 200
    assert (cleared.json()["icon_url"], cleared.json()["website_url"]) == (None, "")
    assert cleared.json()["registry_name"] == "app.acme/acme"
    assert Plugin.objects.get(id=plugin["id"]).icon_id is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"icon": "a" * 64}, "Unknown icon"),
        ({"website_url": "http://acme.test"}, "Website URL must be an HTTPS URL"),
        ({"repository_url": "ftp://acme.test"}, "Repository URL must be"),
    ],
)
def test_unknown_icons_and_plain_links_are_refused(client: Client, fields, message):
    ctx = api_context()

    response = post_json(
        client, "/api/v1/plugins/", ctx["headers"], {"name": "Acme", **fields}
    )

    assert response.status_code == 400
    assert message in response.json()["detail"]
    assert not Plugin.objects.filter(name="Acme").exists()


def test_icon_references_must_be_hashes(client: Client):
    ctx = api_context()
    response = client.post(
        "/api/v1/plugins/",
        data=json.dumps({"name": "Acme", "icon": "../../etc/passwd"}),
        content_type="application/json",
        headers=ctx["headers"],
    )
    assert response.status_code == 422
