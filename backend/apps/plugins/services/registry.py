"""The official MCP Registry: search, entries, OAuth probes and import drafts.

The read API v0.1 is frozen and public. The registry is an index, not a
curated list: anyone can publish there. Catalog integrations therefore come
from the allowlist and its lock file; live search only fills the editor of
a user's own plugin, which a person reviews before saving.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from urllib.parse import quote, urlencode, urlparse

import structlog
from pydantic import JsonValue

from apps.accounts.models import User
from apps.credentials.services.service_definitions import CredentialServiceSvc
from apps.plugins.models import JsonObject
from apps.plugins.services import egress
from apps.plugins.services.catalog import CATALOG
from apps.plugins.services.catalog_lock import REGISTRY_URL, Auth
from apps.plugins.services.icons import IconData, resolve_icon, store_icon
from apps.plugins.services.registry_servers import (
    ImportSetting,
    RegistryEntryError,
    RegistryServer,
    TransportChoice,
    choose_transport,
    import_settings,
    mcp_config,
    parse_server,
)

log = structlog.get_logger(__name__)

MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_SEARCH_RESULTS = 30
_INITIALIZE: JsonObject = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "opencuria", "version": "1"},
    },
}


class RegistryUnavailableError(ValueError):
    """The registry did not answer usefully; the message is safe to show."""


def _get(path: str) -> JsonValue:
    try:
        response = egress.request(
            egress.Outgoing(
                "GET", f"{REGISTRY_URL}{path}", headers={"Accept": "application/json"}
            ),
            max_bytes=MAX_DOCUMENT_BYTES,
        )
    except egress.PublicFetchError as exc:
        raise RegistryUnavailableError(
            f"The MCP Registry is unreachable: {exc}"
        ) from None
    if response.status == 404:
        raise RegistryEntryError("The MCP Registry has no such server")
    if response.status != 200:
        raise RegistryUnavailableError(
            f"The MCP Registry answered with status {response.status}"
        )
    try:
        document: JsonValue = json.loads(response.body)
    except ValueError:
        raise RegistryUnavailableError("The MCP Registry sent invalid JSON") from None
    return document


def fetch_server(name: str, version: str = "latest") -> RegistryServer:
    """Fetch one registry entry (``latest`` or a pinned version)."""
    path = f"/v0.1/servers/{quote(name, safe='')}/versions/{quote(version, safe='')}"
    return parse_server(_get(path))


def fetch_server_document(name: str, version: str) -> JsonObject:
    """Fetch the verbatim ``server`` object of a pinned version."""
    document = _get(
        f"/v0.1/servers/{quote(name, safe='')}/versions/{quote(version, safe='')}"
    )
    server = document.get("server") if isinstance(document, dict) else None
    if not isinstance(server, dict):
        raise RegistryEntryError(f"{name} {version} has no server document")
    parse_server(server)  # Fails on entries without name or version.
    return server


def search(query: str, *, limit: int = MAX_SEARCH_RESULTS) -> list[RegistryServer]:
    """Return the latest versions of servers matching *query* (active only)."""
    params = urlencode(
        {"search": query.strip()[:100], "version": "latest", "limit": limit}
    )
    document = _get(f"/v0.1/servers?{params}")
    raw_servers = document.get("servers") if isinstance(document, dict) else None
    results: list[RegistryServer] = []
    for item in raw_servers if isinstance(raw_servers, list) else []:
        if not isinstance(item, dict):
            continue
        meta = item.get("_meta")
        official = (
            meta.get("io.modelcontextprotocol.registry/official")
            if isinstance(meta, dict)
            else None
        )
        if isinstance(official, dict) and official.get("status") not in {
            None,
            "active",
        }:
            continue
        try:
            results.append(parse_server(item))
        except RegistryEntryError:
            continue
    return results[:limit]


def _publishes_resource_metadata(url: str) -> bool:
    """Whether *url* has OAuth protected-resource metadata (RFC 9728)."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    metadata = f"https://{parsed.netloc}/.well-known/oauth-protected-resource{path}"
    try:
        response = egress.get(metadata, max_bytes=64 * 1024)
        document: JsonValue = json.loads(response.body) if response.body else None
    except (egress.PublicFetchError, ValueError):
        return False
    return (
        response.status == 200
        and isinstance(document, dict)
        and bool(document.get("authorization_servers"))
    )


def probe_auth(url: str) -> Auth:
    """Whether an MCP remote signs in with OAuth.

    The registry does not say; an unauthenticated ``initialize`` does: 401
    with a Bearer challenge, or 401 and protected-resource metadata.
    Unreachable remotes count as needing no sign-in.
    """
    try:
        response = egress.request(
            egress.Outgoing(
                "POST",
                url,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
                json_body=_INITIALIZE,
            ),
            max_bytes=64 * 1024,
            follow_redirects=False,
        )
    except egress.PublicFetchError:
        log.info("mcp_remote_probe_failed", url=url)
        return "none"
    if response.status != 401:
        return "none"
    challenge = response.headers.get("www-authenticate", "").lower()
    if "bearer" in challenge or "resource_metadata" in challenge:
        return "oauth"
    return "oauth" if _publishes_resource_metadata(url) else "none"


@dataclass(frozen=True)
class ImportDraft:
    """What a registry entry fills into the plugin editor (nothing is saved)."""

    server: RegistryServer
    choice: TransportChoice
    auth: Auth
    key: str
    icon: IconData | None

    @property
    def config(self) -> JsonObject:
        """The ``mcpServers`` JSON the editors import."""
        return mcp_config(self.choice, self.key)

    @property
    def settings(self) -> list[ImportSetting]:
        """The non-secret values the user gives, as plugin settings."""
        return import_settings(self.choice)[2]


def import_draft(name: str, version: str = "latest") -> ImportDraft:
    """Fetch an entry, choose its transport, probe its sign-in and store its icon.

    Raises:
        RegistryEntryError: For unknown or unrunnable entries.
        RegistryUnavailableError: When the registry cannot be reached.
    """
    server = fetch_server(name, version)
    choice = choose_transport(server)
    auth = probe_auth(choice.url) if choice.transport != "stdio" else "none"
    icon = resolve_icon(server)
    if icon is not None:
        store_icon(icon)
    key = server.display_title.lower().replace(" ", "-")
    return ImportDraft(server=server, choice=choice, auth=auth, key=key, icon=icon)


def matching_oauth_service(
    url: str, *, org_id: uuid.UUID, user: User
) -> uuid.UUID | None:
    """Return a visible MCP OAuth credential service of exactly this URL."""
    for service in CredentialServiceSvc().list_services(org_id=org_id, user=user):
        if service.credential_type == "mcp_oauth" and service.oauth_server_url == url:
            return service.id
    return None


def catalog_integrations() -> dict[str, uuid.UUID]:
    """Return catalog plugin ids by registry name (search results link them)."""
    return {entry.registry_name: entry.id for entry in CATALOG}
