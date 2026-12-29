"""The MCP Registry client: search, entries, sign-in probes and import drafts."""

from __future__ import annotations

import json
from typing import Any

import pytest

from apps.credentials.models import CredentialService
from apps.organizations.models import Organization
from apps.plugins.models import PluginIcon
from apps.plugins.services import egress, registry
from apps.plugins.services.catalog import NOTION_PLUGIN_ID
from apps.plugins.services.egress import EgressResponse, Outgoing, PublicFetchError
from apps.plugins.services.icons import IconData
from apps.plugins.services.registry import (
    RegistryUnavailableError,
    catalog_integrations,
    fetch_server,
    fetch_server_document,
    import_draft,
    matching_oauth_service,
    probe_auth,
    search,
)
from apps.plugins.services.registry_servers import RegistryEntryError
from tests.apps.accounts.factories import create_user

BASE = registry.REGISTRY_URL


def answer(
    status: int, body: Any = None, headers: dict[str, str] | None = None
) -> EgressResponse:
    data = json.dumps(body).encode() if body is not None else b""
    return EgressResponse(status, "x", data, headers or {})


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Answer registry calls from a table; record what was sent."""
    table: dict[str, Any] = {"sent": []}

    def request(outgoing: Outgoing, **options: Any) -> EgressResponse:
        table["sent"].append((outgoing, options))
        found = table.get(outgoing.url)
        if isinstance(found, Exception):
            raise found
        return found or answer(404)

    monkeypatch.setattr(egress, "request", request)
    return table


def server(name: str = "app.acme/acme", **fields: Any) -> dict[str, Any]:
    return {"name": name, "version": "1.0.0", **fields}


def test_search_keeps_active_runnable_entries(requests):
    url = f"{BASE}/v0.1/servers?search=acme&version=latest&limit=30"
    requests[url] = answer(
        200,
        {
            "servers": [
                {"server": server(title="Acme"), "_meta": {}},
                {
                    "server": server("app.old/old"),
                    "_meta": {
                        "io.modelcontextprotocol.registry/official": {
                            "status": "deleted"
                        }
                    },
                },
                {"server": {"name": "no-version"}},
                "noise",
            ]
        },
    )

    results = search("  acme ")

    assert [result.display_title for result in results] == ["Acme"]


def test_entries_are_fetched_by_name_and_version(requests):
    requests[f"{BASE}/v0.1/servers/app.acme%2Facme/versions/1.0.0"] = answer(
        200, {"server": server(title="Acme"), "_meta": {}}
    )

    assert fetch_server("app.acme/acme", "1.0.0").title == "Acme"
    assert fetch_server_document("app.acme/acme", "1.0.0")["title"] == "Acme"
    with pytest.raises(RegistryEntryError, match="no such server"):
        fetch_server("app.acme/missing")


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        (PublicFetchError("The request failed"), "unreachable"),
        (answer(500), "status 500"),
        (EgressResponse(200, "x", b"{not json"), "invalid JSON"),
    ],
)
def test_registry_failures_are_reported_safely(requests, failure, message):
    requests[f"{BASE}/v0.1/servers/a%2Fb/versions/latest"] = failure
    with pytest.raises(RegistryUnavailableError, match=message):
        fetch_server("a/b")


def test_a_document_without_server_is_refused(requests):
    requests[f"{BASE}/v0.1/servers/a%2Fb/versions/1"] = answer(200, {"x": 1})
    with pytest.raises(RegistryEntryError, match="no server document"):
        fetch_server_document("a/b", "1")


@pytest.mark.parametrize(
    ("response", "auth"),
    [
        (
            answer(401, headers={"www-authenticate": 'Bearer resource_metadata="x"'}),
            "oauth",
        ),
        (answer(401, headers={"www-authenticate": "Bearer realm=x"}), "oauth"),
        (answer(200, {"result": {}}), "none"),
        (PublicFetchError("down"), "none"),
    ],
)
def test_probes_find_oauth_from_an_unauthenticated_initialize(requests, response, auth):
    requests["https://mcp.acme.test/mcp"] = response

    assert probe_auth("https://mcp.acme.test/mcp") == auth
    outgoing, options = requests["sent"][0]
    assert (outgoing.method, options["follow_redirects"]) == ("POST", False)
    assert isinstance(outgoing.json_body, dict)
    assert outgoing.json_body["method"] == "initialize"


@pytest.mark.django_db
def test_import_drafts_probe_sign_in_and_store_the_icon(requests, monkeypatch):
    requests[f"{BASE}/v0.1/servers/app.acme%2Facme/versions/latest"] = answer(
        200,
        {
            "server": server(
                title="Acme Cloud",
                remotes=[
                    {"type": "streamable-http", "url": "https://mcp.acme.test/mcp"}
                ],
            )
        },
    )
    requests["https://mcp.acme.test/mcp"] = answer(
        401, headers={"www-authenticate": "Bearer"}
    )
    icon = IconData("image/png", b"png-bytes", "registry")
    monkeypatch.setattr(registry, "resolve_icon", lambda _server: icon)

    draft = import_draft("app.acme/acme")

    assert (draft.auth, draft.key) == ("oauth", "acme-cloud")
    assert draft.config == {
        "mcpServers": {
            "acme-cloud": {"type": "http", "url": "https://mcp.acme.test/mcp"}
        }
    }
    assert PluginIcon.objects.filter(sha256=icon.sha256).exists()


@pytest.mark.django_db
def test_stdio_drafts_need_no_probe_and_may_lack_an_icon(requests, monkeypatch):
    requests[f"{BASE}/v0.1/servers/app.acme%2Facme/versions/2"] = answer(
        200,
        server(
            packages=[
                {
                    "registryType": "npm",
                    "identifier": "acme",
                    "transport": {"type": "stdio"},
                }
            ]
        ),
    )
    monkeypatch.setattr(registry, "resolve_icon", lambda _server: None)

    draft = import_draft("app.acme/acme", "2")

    assert (draft.auth, draft.icon) == ("none", None)
    assert len(requests["sent"]) == 1


@pytest.mark.django_db
def test_oauth_services_match_exactly_the_remote_url():
    organization = Organization.objects.create(name="Org", slug="org-registry")
    user = create_user(email="registry@example.test")
    service = CredentialService.objects.create(
        name="Acme OAuth",
        slug="acme-oauth",
        credential_type="mcp_oauth",
        oauth_server_url="https://mcp.acme.test/mcp",
    )

    found = matching_oauth_service(
        "https://mcp.acme.test/mcp", org_id=organization.id, user=user
    )
    missing = matching_oauth_service(
        "https://mcp.acme.test/mcp/", org_id=organization.id, user=user
    )

    assert (found, missing) == (service.id, None)


def test_search_results_point_at_catalog_integrations():
    assert catalog_integrations()["com.notion/mcp"] == NOTION_PLUGIN_ID


@pytest.mark.parametrize(
    ("metadata", "auth"),
    [
        (answer(200, {"authorization_servers": ["https://auth.acme.test"]}), "oauth"),
        (answer(200, {"resource": "https://mcp.acme.test/mcp"}), "none"),
        (answer(404), "none"),
        (EgressResponse(200, "x", b"{broken"), "none"),
        (PublicFetchError("down"), "none"),
    ],
)
def test_a_bare_401_asks_the_protected_resource_metadata(requests, metadata, auth):
    requests["https://mcp.acme.test/mcp/"] = answer(401)
    well_known = "https://mcp.acme.test/.well-known/oauth-protected-resource/mcp"
    requests[well_known] = metadata

    assert probe_auth("https://mcp.acme.test/mcp/") == auth
