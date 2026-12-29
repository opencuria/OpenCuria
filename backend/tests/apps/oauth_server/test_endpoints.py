"""Discovery documents name the public origin and the MCP endpoint only."""

from __future__ import annotations

from apps.oauth_server import endpoints

from .conftest import PUBLIC_URL


def test_protected_resource_metadata_points_at_the_issuer() -> None:
    metadata = endpoints.protected_resource_metadata()

    assert metadata["resource"] == f"{PUBLIC_URL}/api/v1/mcp"
    assert metadata["authorization_servers"] == [PUBLIC_URL]
    assert metadata["scopes_supported"] == ["mcp"]
    assert endpoints.resource_metadata_url() == (
        f"{PUBLIC_URL}/.well-known/oauth-protected-resource/api/v1/mcp"
    )


def test_authorization_server_metadata_offers_cimd_dcr_and_pkce() -> None:
    metadata = endpoints.authorization_server_metadata()

    assert metadata["issuer"] == PUBLIC_URL
    assert metadata["authorization_endpoint"] == f"{PUBLIC_URL}/api/v1/oauth/authorize"
    assert metadata["token_endpoint"] == f"{PUBLIC_URL}/api/v1/oauth/token"
    assert metadata["registration_endpoint"] == f"{PUBLIC_URL}/api/v1/oauth/register"
    assert metadata["revocation_endpoint"] == f"{PUBLIC_URL}/api/v1/oauth/revoke"
    # Claude uses CIMD only with both of these; offline_access asks for refresh.
    assert metadata["client_id_metadata_document_supported"] is True
    assert metadata["token_endpoint_auth_methods_supported"] == ["none"]
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert "offline_access" in metadata["scopes_supported"]
    assert metadata["grant_types_supported"] == ["authorization_code", "refresh_token"]


def test_the_mcp_resource_tolerates_a_trailing_slash_only(settings) -> None:
    assert endpoints.is_mcp_resource(f"{PUBLIC_URL}/api/v1/mcp")
    assert endpoints.is_mcp_resource(f"{PUBLIC_URL}/api/v1/mcp/")
    assert not endpoints.is_mcp_resource(f"{PUBLIC_URL}/api/v1/mcp/x")
    assert not endpoints.is_mcp_resource("https://other.example.com/api/v1/mcp")
    settings.PUBLIC_URL = f"{PUBLIC_URL}/"
    assert endpoints.issuer() == PUBLIC_URL
