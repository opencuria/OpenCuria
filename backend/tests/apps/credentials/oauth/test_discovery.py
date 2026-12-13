"""Tests for MCP OAuth metadata discovery and dynamic client registration."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest
from pydantic import JsonValue

from apps.credentials.exceptions import OAuthError
from apps.credentials.models import McpOAuthClientRegistration
from apps.credentials.oauth import discovery, transport
from apps.credentials.oauth.discovery import (
    _post_registration,
    discover,
    metadata_text,
    register_client,
    validated_scope,
)
from common.utils import decrypt_value

SERVER = "https://mcp.example/mcp"
ISSUER = "https://auth.example/tenant"
CALLBACK = "https://app.example/api/v1/mcp-oauth/callback/"

Response = tuple[int, dict[str, str], JsonValue]


@dataclass
class FakeOAuthServer:
    """Answers OAuth HTTP requests from a table; records every request."""

    routes: dict[tuple[str, str], Response] = field(default_factory=dict)
    requests: list[tuple[str, str, JsonValue]] = field(default_factory=list)

    def request(
        self,
        method: str,
        url: str,
        *,
        data: dict[str, str] | None = None,
        json_body: JsonValue = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        del data, headers
        self.requests.append((method, url, json_body))
        if (method, url) not in self.routes:
            raise OAuthError("OAuth endpoint request failed")
        return self.routes[(method, url)]

    def json(self, url: str, document: JsonValue, status: int = 200) -> None:
        self.routes[("GET", url)] = (status, {}, document)

    def fetched(self) -> list[str]:
        return [url for method, url, _ in self.requests if method == "GET"]


def _issuer_metadata(**overrides: JsonValue) -> dict[str, JsonValue]:
    return {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/authorize",
        "token_endpoint": f"{ISSUER}/token",
        "registration_endpoint": f"{ISSUER}/register",
        "code_challenge_methods_supported": ["S256"],
        "scopes_supported": ["mcp:read"],
        **overrides,
    }


@pytest.fixture
def server(
    monkeypatch: pytest.MonkeyPatch, fake_dns: dict[str, list[str]]
) -> FakeOAuthServer:
    """An MCP server without a challenge, its PRM and RFC 8414 issuer metadata."""
    del fake_dns
    fake = FakeOAuthServer()
    monkeypatch.setattr(transport, "request", fake.request)
    fake.routes[("GET", SERVER)] = (200, {}, None)
    fake.json(
        "https://mcp.example/.well-known/oauth-protected-resource/mcp",
        {"resource": "https://mcp.example", "authorization_servers": [ISSUER]},
    )
    fake.json(
        "https://auth.example/.well-known/oauth-authorization-server/tenant",
        _issuer_metadata(),
    )
    return fake


def test_discovery_without_a_challenge_uses_the_well_known_documents(
    server: FakeOAuthServer,
) -> None:
    """The path-inserted PRM and issuer metadata are found; no scope is hinted."""
    protected, metadata, resource = discover(SERVER)

    assert resource == "https://mcp.example"
    assert protected["_challenge_scope"] == ""
    assert protected["authorization_servers"] == [ISSUER]
    assert metadata == _issuer_metadata()
    assert server.fetched() == [
        SERVER,
        "https://mcp.example/.well-known/oauth-protected-resource/mcp",
        "https://auth.example/.well-known/oauth-authorization-server/tenant",
    ]


def test_a_401_challenge_names_the_metadata_url_and_the_scope(
    server: FakeOAuthServer,
) -> None:
    """The challenge's resource_metadata is fetched first; its scope is kept."""
    metadata_url = "https://mcp.example/meta/prm"
    server.routes[("GET", SERVER)] = (
        401,
        {
            "www-authenticate": (
                f'Bearer resource_metadata="{metadata_url}", '
                'scope="mcp:read   mcp:write", Basic realm="x"'
            )
        },
        None,
    )
    server.json(metadata_url, {"resource": SERVER, "authorization_servers": [ISSUER]})

    protected, _, resource = discover(SERVER)

    assert resource == SERVER
    assert protected["_challenge_scope"] == "mcp:read mcp:write"
    assert server.fetched()[1] == metadata_url


def test_an_unusable_challenge_scope_is_dropped(server: FakeOAuthServer) -> None:
    """A scope with characters outside RFC 6749 scope tokens reads as empty."""
    server.routes[("GET", SERVER)] = (
        401,
        {"www-authenticate": 'Bearer scope="mcp\\read"'},
        None,
    )

    protected, _, _ = discover(SERVER)

    assert protected["_challenge_scope"] == ""


def test_a_metadata_url_on_another_origin_is_refused(server: FakeOAuthServer) -> None:
    """The challenge cannot send discovery to a host the MCP server does not own."""
    server.routes[("GET", SERVER)] = (
        401,
        {"www-authenticate": 'Bearer resource_metadata="https://evil.example/prm"'},
        None,
    )

    with pytest.raises(OAuthError, match="escaped its MCP origin"):
        discover(SERVER)

    assert "https://evil.example/prm" not in server.fetched()


@pytest.mark.parametrize(
    "resource",
    [
        "https://evil.example/mcp",
        "https://mcp.example/other",
        "https://mcp.example:8443/mcp",
        "http://mcp.example/mcp",
        "https://mcp.example/mcp?x=1",
        "https://mcp.example/mc",
    ],
)
def test_a_protected_resource_must_name_this_server(
    server: FakeOAuthServer, resource: str
) -> None:
    """Every PRM candidate naming another resource is skipped; discovery fails."""
    for url in (
        "https://mcp.example/.well-known/oauth-protected-resource/mcp",
        "https://mcp.example/mcp/.well-known/oauth-protected-resource",
        "https://mcp.example/.well-known/oauth-protected-resource",
    ):
        server.json(url, {"resource": resource, "authorization_servers": [ISSUER]})

    with pytest.raises(OAuthError, match="unavailable or mismatched"):
        discover(SERVER)


@pytest.mark.parametrize("servers", [None, [], [7], "https://auth.example/tenant"])
def test_the_protected_resource_must_name_an_authorization_server(
    server: FakeOAuthServer, servers: JsonValue
) -> None:
    """Missing, empty or non-text authorization_servers fail."""
    server.json(
        "https://mcp.example/.well-known/oauth-protected-resource/mcp",
        {"resource": "https://mcp.example", "authorization_servers": servers},
    )

    with pytest.raises(OAuthError, match="does not identify an authorization server"):
        discover(SERVER)


def test_issuer_metadata_must_name_the_same_issuer(server: FakeOAuthServer) -> None:
    """Documents for another issuer are skipped at every well-known candidate."""
    for url in (
        "https://auth.example/.well-known/oauth-authorization-server/tenant",
        "https://auth.example/.well-known/openid-configuration/tenant",
        "https://auth.example/tenant/.well-known/oauth-authorization-server",
        "https://auth.example/tenant/.well-known/openid-configuration",
        "https://auth.example/.well-known/oauth-authorization-server",
        "https://auth.example/.well-known/openid-configuration",
    ):
        server.json(url, _issuer_metadata(issuer="https://auth.example/other"))

    with pytest.raises(OAuthError, match="metadata is unavailable"):
        discover(SERVER)


def test_openid_configuration_is_a_fallback_for_issuer_metadata(
    server: FakeOAuthServer,
) -> None:
    """A failing RFC 8414 document falls through to OpenID discovery."""
    server.json(
        "https://auth.example/.well-known/oauth-authorization-server/tenant",
        {"error": "not found"},
        status=404,
    )
    server.json(
        "https://auth.example/.well-known/openid-configuration/tenant",
        _issuer_metadata(),
    )

    _, metadata, _ = discover(SERVER)

    assert metadata["issuer"] == ISSUER


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"code_challenge_methods_supported": ["plain"]}, "PKCE S256"),
        ({"code_challenge_methods_supported": None}, "PKCE S256"),
        ({"token_endpoint": None}, "missing required endpoints"),
        ({"authorization_endpoint": "http://auth.example/authorize"}, "HTTPS"),
    ],
)
def test_issuer_metadata_needs_https_endpoints_and_s256(
    server: FakeOAuthServer, overrides: dict[str, JsonValue], message: str
) -> None:
    """The flow refuses servers without PKCE S256 or safe endpoints."""
    server.json(
        "https://auth.example/.well-known/oauth-authorization-server/tenant",
        _issuer_metadata(**overrides),
    )

    with pytest.raises(OAuthError, match=message):
        discover(SERVER)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://mcp.example/mcp",
        "https://user:pass@mcp.example/mcp",
        "https://mcp.example/mcp?token=secret",
        "https://mcp.example/mcp#fragment",
    ],
)
def test_server_urls_must_be_plain_https(server: FakeOAuthServer, url: str) -> None:
    """Invalid or unnormalized MCP URLs fail before any request."""
    with pytest.raises(OAuthError):
        discover(url)

    assert server.requests == []


def test_server_urls_must_be_stored_normalized(server: FakeOAuthServer) -> None:
    """Surrounding whitespace is not silently stripped from a stored URL."""
    with pytest.raises(OAuthError, match="must be normalized"):
        discover(f" {SERVER} ")

    assert server.requests == []


def test_servers_resolving_to_private_addresses_are_refused(
    server: FakeOAuthServer, fake_dns: dict[str, list[str]]
) -> None:
    """SSRF guard: a private answer for the MCP host stops discovery."""
    fake_dns["mcp.example"] = ["10.0.0.5"]

    with pytest.raises(OAuthError, match="private or local"):
        discover(SERVER)

    assert server.requests == []


def test_validated_scope_normalizes_whitespace() -> None:
    """Scope tokens are joined by single spaces."""
    assert validated_scope("  read\twrite  ") == "read write"
    assert validated_scope("") == ""


@pytest.mark.parametrize("scope", ['a"b', "a\\b", "x" * 2049, "café"])
def test_validated_scope_rejects_invalid_tokens(scope: str) -> None:
    """Quotes, backslashes, non-ASCII and oversized scopes are refused."""
    with pytest.raises(OAuthError, match="scope is invalid"):
        validated_scope(scope)


def test_metadata_text_requires_a_string() -> None:
    """Metadata fields read as text or fail."""
    assert metadata_text({"issuer": ISSUER}, "issuer") == ISSUER
    with pytest.raises(OAuthError, match="missing required endpoints"):
        metadata_text({"issuer": 7}, "issuer")
    with pytest.raises(OAuthError):
        metadata_text({}, "issuer")


# --- Dynamic client registration -----------------------------------------


@pytest.mark.django_db
def test_registration_posts_the_opencuria_client_and_stores_it(
    server: FakeOAuthServer,
) -> None:
    """A public client (method none) is registered once with the callback."""
    server.routes[("POST", f"{ISSUER}/register")] = (
        201,
        {},
        {"client_id": "client-1", "token_endpoint_auth_method": "none"},
    )

    registration = register_client(SERVER, CALLBACK, _issuer_metadata())

    method, url, body = server.requests[-1]
    assert (method, url) == ("POST", f"{ISSUER}/register")
    assert body == {
        "client_name": "OpenCuria",
        "redirect_uris": [CALLBACK],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    stored = McpOAuthClientRegistration.objects.get(id=registration.id)
    assert (stored.client_id, stored.issuer, stored.encrypted_client_secret) == (
        "client-1",
        ISSUER,
        "",
    )
    assert stored.token_endpoint == f"{ISSUER}/token"
    assert stored.scopes_supported == ["mcp:read"]


@pytest.mark.django_db
def test_an_existing_registration_is_reused_without_a_request(
    server: FakeOAuthServer,
) -> None:
    """One registration per server, callback and issuer."""
    server.routes[("POST", f"{ISSUER}/register")] = (201, {}, {"client_id": "c-1"})
    first = register_client(SERVER, CALLBACK, _issuer_metadata())
    requests = len(server.requests)

    again = register_client(SERVER, CALLBACK, _issuer_metadata())

    assert again.id == first.id
    assert len(server.requests) == requests


@pytest.mark.django_db
def test_confidential_clients_store_their_secret_encrypted(
    server: FakeOAuthServer,
) -> None:
    """Without method none the first supported secret method is used."""
    server.routes[("POST", f"{ISSUER}/register")] = (
        201,
        {},
        {
            "client_id": "client-2",
            "client_secret": "s3cret",
            "token_endpoint_auth_method": "client_secret_basic",
        },
    )
    metadata = _issuer_metadata(
        token_endpoint_auth_methods_supported=[
            "private_key_jwt",
            "client_secret_post",
            "client_secret_basic",
        ]
    )

    registration = register_client(SERVER, CALLBACK, metadata)

    assert server.requests[-1][2] is not None
    assert registration.token_endpoint_auth_method == "client_secret_basic"
    assert registration.encrypted_client_secret != "s3cret"
    assert decrypt_value(registration.encrypted_client_secret) == "s3cret"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"token_endpoint_auth_method": "none"}, "response is invalid"),
        ({"client_id": "", "token_endpoint_auth_method": "none"}, "invalid"),
        ({"client_id": "c", "token_endpoint_auth_method": "basic"}, "invalid"),
        (
            {
                "client_id": "c",
                "client_secret": "x",
                "token_endpoint_auth_method": "none",
            },
            "credentials are invalid",
        ),
        (["client_id"], "registration failed"),
    ],
)
def test_invalid_registration_answers_store_nothing(
    server: FakeOAuthServer, answer: JsonValue, message: str
) -> None:
    """A public client never accepts a secret; the method must match."""
    server.routes[("POST", f"{ISSUER}/register")] = (201, {}, answer)

    with pytest.raises(OAuthError, match=message):
        register_client(SERVER, CALLBACK, _issuer_metadata())

    assert not McpOAuthClientRegistration.objects.filter(issuer=ISSUER).exists()


@pytest.mark.django_db
def test_a_secret_method_without_a_secret_is_refused(server: FakeOAuthServer) -> None:
    """client_secret_basic needs a non-empty secret."""
    server.routes[("POST", f"{ISSUER}/register")] = (
        201,
        {},
        {"client_id": "c", "token_endpoint_auth_method": "client_secret_basic"},
    )
    metadata = _issuer_metadata(
        token_endpoint_auth_methods_supported=["client_secret_basic"]
    )

    with pytest.raises(OAuthError, match="credentials are invalid"):
        register_client(SERVER, CALLBACK, metadata)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"registration_endpoint": None}, "dynamic client registration"),
        (
            {"token_endpoint_auth_methods_supported": ["private_key_jwt"]},
            "no supported",
        ),
        ({"token_endpoint_auth_methods_supported": "none"}, "metadata is invalid"),
        ({"registration_endpoint": "https://10.0.0.1/register"}, "private or local"),
    ],
)
def test_servers_without_usable_registration_are_refused(
    server: FakeOAuthServer, overrides: dict[str, JsonValue], message: str
) -> None:
    """No registration endpoint, no common auth method or an unsafe endpoint."""
    with pytest.raises(OAuthError, match=message):
        register_client(SERVER, CALLBACK, _issuer_metadata(**overrides))

    assert not [r for r in server.requests if r[0] == "POST"]


@pytest.mark.django_db
def test_registration_http_errors_are_one_generic_error(
    server: FakeOAuthServer,
) -> None:
    """A failed registration request never relays the server's answer."""
    server.routes[("POST", f"{ISSUER}/register")] = (400, {}, {"error": "secret"})

    with pytest.raises(OAuthError, match="registration failed") as raised:
        register_client(SERVER, CALLBACK, _issuer_metadata())

    assert "secret" not in str(raised.value)


@pytest.mark.django_db
def test_dcr_is_json_and_discovery_requires_prm_matching_resource_and_s256(
    monkeypatch,
):

    monkeypatch.setattr(
        transport,
        "validate_endpoint",
        lambda url, **kwargs: (url, ("93.184.216.34",)),
    )
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(method=method, url=url, **kwargs)
        return 201, {}, {"client_id": "registered"}

    monkeypatch.setattr(transport, "request", fake_request)
    assert _post_registration(
        "https://auth.example/register", {"redirect_uris": ["https://back/cb"]}
    ) == {"client_id": "registered"}
    assert seen["method"] == "POST"
    assert seen["json_body"] == {"redirect_uris": ["https://back/cb"]}

    prm = {
        "resource": "https://mcp.example",
        "authorization_servers": ["https://auth.example/tenant"],
        "scopes_supported": ["mcp:read"],
    }
    metadata = {
        "issuer": "https://auth.example/tenant",
        "authorization_endpoint": "https://auth.example/tenant/authorize",
        "token_endpoint": "https://auth.example/tenant/token",
        "code_challenge_methods_supported": ["S256"],
    }
    monkeypatch.setattr(
        transport,
        "request",
        lambda method, url, **kwargs: (
            401,
            {
                "www-authenticate": 'Bearer realm="mcp", scope="mcp:read mcp:write"',
            },
            None,
        ),
    )
    monkeypatch.setattr(
        discovery,
        "_get_json",
        lambda url: prm if "protected-resource" in url else metadata,
    )
    discovered = discover("https://mcp.example/mcp")
    assert discovered[2] == "https://mcp.example"
    assert discovered[0]["_challenge_scope"] == "mcp:read mcp:write"
    prm["resource"] = "https://evil.example/mcp"
    with pytest.raises(OAuthError, match="unavailable or mismatched"):
        discover("https://mcp.example/mcp")
    prm["resource"] = "https://mcp.example"
    metadata["code_challenge_methods_supported"] = []
    with pytest.raises(OAuthError, match="PKCE S256"):
        discover("https://mcp.example/mcp")
